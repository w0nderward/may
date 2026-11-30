"""Service forecasts, monthly summaries, gas price alerts and the Home
Assistant fill-up nudge."""
import json
import sys
import types
from datetime import date, timedelta

import pytest

from app import db
from app.models import (AppSettings, FuelLog, FuelStation, InAppNotification, MaintenanceSchedule,
                        PushSubscription)


def _log(vehicle, user, when, odometer, volume, price=1.5, full=True):
    log = FuelLog(vehicle_id=vehicle.id, user_id=user.id, date=when, odometer=odometer, volume=volume,
                  price_per_unit=price, total_cost=round(volume * price, 2), is_full_tank=full)
    db.session.add(log)
    db.session.commit()
    return log


def _titles(user):
    return [n.title for n in InAppNotification.query.filter_by(user_id=user.id).all()]


@pytest.fixture
def fake_webpush(monkeypatch):
    sent = []

    class WebPushException(Exception):
        pass

    def webpush(subscription_info, data, **kwargs):
        sent.append(json.loads(data))

    module = types.ModuleType('pywebpush')
    module.webpush = webpush
    module.WebPushException = WebPushException
    monkeypatch.setitem(sys.modules, 'pywebpush', module)
    return sent


def _push_device(user):
    db.session.add(PushSubscription(user_id=user.id, endpoint=f'https://push.example/{user.id}',
                                    p256dh='p', auth='a'))
    db.session.commit()


# -- service forecast ------------------------------------------------------------

@pytest.fixture
def oil_change(sample_vehicle, test_user):
    today = date.today()
    _log(sample_vehicle, test_user, today - timedelta(days=60), 1000, 40)
    _log(sample_vehicle, test_user, today, 4000, 40)          # 50 km a day
    schedule = MaintenanceSchedule(vehicle_id=sample_vehicle.id, user_id=test_user.id,
                                   name='Oil change', maintenance_type='oil_change',
                                   interval_km=5000, next_due_odometer=4500)
    db.session.add(schedule)
    db.session.commit()
    return schedule


def test_forecast_estimates_date_from_driving(oil_change):
    from app.services.service_forecast import forecast
    est = forecast(oil_change)
    assert est['by'] == 'distance'
    assert est['rate'] == pytest.approx(50)
    assert est['date'] == date.today() + timedelta(days=10)


def test_forecast_needs_history(sample_vehicle, test_user):
    from app.services.service_forecast import forecast
    s = MaintenanceSchedule(vehicle_id=sample_vehicle.id, user_id=test_user.id, name='Tyres',
                            maintenance_type='tires', next_due_odometer=9000)
    db.session.add(s)
    db.session.commit()
    assert forecast(s) is None


def test_service_forecast_notifies_once_per_cycle(oil_change, test_user):
    from app.services.service_forecast import notify_upcoming
    assert notify_upcoming() == 1
    assert any('Oil change due in about 10 days' in t for t in _titles(test_user))
    assert notify_upcoming() == 0


def test_service_forecast_respects_preference(oil_change, test_user):
    from app.services.service_forecast import notify_upcoming
    test_user.service_forecast_alerts = False
    db.session.commit()
    assert notify_upcoming() == 0


def test_maintenance_page_shows_estimate(auth_client, oil_change):
    assert b'data-service-forecast' in auth_client.get('/maintenance/').data


# -- monthly summary ---------------------------------------------------------------

def test_monthly_summary_content_and_once_only(app, sample_vehicle, test_user):
    from app.services import monthly_summary
    _log(sample_vehicle, test_user, date(2026, 10, 25), 1000, 40)
    _log(sample_vehicle, test_user, date(2026, 11, 5), 1500, 40)   # 8 L/100km
    _log(sample_vehicle, test_user, date(2026, 11, 20), 2000, 40)
    assert monthly_summary.send_if_due(today=date(2026, 12, 1)) == 1
    note = InAppNotification.query.filter_by(user_id=test_user.id).one()
    assert note.title.startswith('November: 2 fill-ups')
    assert '8.0' in note.message
    assert monthly_summary.send_if_due(today=date(2026, 12, 2)) is None


def test_monthly_summary_skips_quiet_months_and_opt_out(app, sample_vehicle, test_user):
    from app.services import monthly_summary
    assert monthly_summary.build(test_user, 2026, 11) is None
    test_user.monthly_summary = False
    db.session.commit()
    _log(sample_vehicle, test_user, date(2026, 11, 5), 1500, 40)
    assert monthly_summary.send_if_due(today=date(2026, 12, 1)) == 0


def test_previous_month_wraps_year():
    from app.services.monthly_summary import previous_month
    assert previous_month(date(2027, 1, 1)) == (2026, 12)


# -- gas price alerts ------------------------------------------------------------

def test_price_move_message_thresholds():
    from app.services.eia_prices import price_move_message
    assert price_move_message('Chicago', {'price': 2.95, 'period': 'p'}, {'price': 3.00, 'period': 'q'}) is None
    title, msg = price_move_message('Chicago', {'price': 2.88, 'period': '2026-11-23'},
                                    {'price': 3.00, 'period': '2026-11-16'})
    assert title == 'Gas is down 12¢ in Chicago' and '$2.88' in msg
    assert price_move_message('Chicago', {'price': 3.20, 'period': 'p'},
                              {'price': 3.05, 'period': 'q'})[0] == 'Gas is up 15¢ in Chicago'


def test_price_alert_goes_to_usd_users_once_per_week(app, test_user, monkeypatch):
    from app.services import eia_prices
    test_user.currency = 'USD'
    db.session.commit()
    AppSettings.set(eia_prices.SETTING_KEY, 'k')
    AppSettings.set(eia_prices.SETTING_REGION, 'YORD')
    monkeypatch.setattr(eia_prices, 'fetch_weeks', lambda *a, **k: [
        {'period': '2026-11-23', 'price': 2.88}, {'period': '2026-11-16', 'price': 3.00}])
    from app.models import User
    usd_users = sum(1 for u in User.query.all() if (u.currency or '').upper() == 'USD')
    assert eia_prices.check_price_move() == usd_users
    assert 'Gas is down 12¢ in Chicago' in _titles(test_user)
    assert eia_prices.check_price_move() is None


# -- Home Assistant fill-up nudge --------------------------------------------------

@pytest.fixture
def nudge_setup(test_user, sample_vehicle):
    key = test_user.generate_api_key()
    station = FuelStation(user_id=test_user.id, name="Casey's", latitude=41.8800, longitude=-87.6300)
    db.session.add(station)
    db.session.commit()
    return {'Authorization': f'Bearer {key}'}, station


def test_nudge_sends_push_to_open_quick_fuel(client, nudge_setup, test_user, fake_webpush):
    headers, station = nudge_setup
    _push_device(test_user)
    resp = client.post('/api/v1/nudge/fill-up', json={'latitude': 41.8801, 'longitude': -87.6300},
                       headers=headers)
    body = resp.get_json()
    assert body['sent'] is True and body['station']['name'] == "Casey's"
    assert fake_webpush[0]['url'] == f'/fuel/quick?station_id={station.id}'
    # Rate-limited
    again = client.post('/api/v1/nudge/fill-up', json={'latitude': 41.8801, 'longitude': -87.63},
                        headers=headers).get_json()
    assert again['sent'] is False and again['reason'] == 'recently_nudged'


def test_nudge_reasons(client, nudge_setup, test_user, sample_vehicle, fake_webpush):
    headers, _ = nudge_setup
    far = client.post('/api/v1/nudge/fill-up', json={'latitude': 41.90, 'longitude': -87.63},
                      headers=headers).get_json()
    assert far['reason'] == 'no_station_nearby'
    near = {'latitude': 41.8801, 'longitude': -87.63}
    assert client.post('/api/v1/nudge/fill-up', json=near, headers=headers).get_json()['reason'] == 'no_push_devices'
    _push_device(test_user)
    _log(sample_vehicle, test_user, date.today(), 1000, 30)
    assert client.post('/api/v1/nudge/fill-up', json=near, headers=headers).get_json()['reason'] == 'already_logged'


def test_nudge_requires_api_key_and_location(client, nudge_setup):
    headers, _ = nudge_setup
    assert client.post('/api/v1/nudge/fill-up', json={'latitude': 1, 'longitude': 1}).status_code == 401
    assert client.post('/api/v1/nudge/fill-up', json={}, headers=headers).status_code == 400


def test_quick_fuel_preselects_station(auth_client, nudge_setup, sample_vehicle):
    _, station = nudge_setup
    html = auth_client.get(f'/fuel/quick?station_id={station.id}').get_data(as_text=True)
    assert f'value="{station.id}"' in html and 'selected' in html
    assert 'value="Casey&#39;s"' in html or "value=\"Casey's\"" in html


# -- settings ----------------------------------------------------------------------

def test_digest_preferences_saved(auth_client, test_user):
    auth_client.post('/auth/notifications', data={'notification_method': 'email', 'reminder_days_before': '7',
                                                  'economy_alert_threshold': '15', 'monthly_summary': 'on'})
    db.session.refresh(test_user)
    assert test_user.monthly_summary is True
    assert test_user.price_alerts is False and test_user.service_forecast_alerts is False
