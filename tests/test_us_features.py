"""Route-level tests: receipt scan, same-as-last, nearest station data, VIN
lookup, NHTSA recalls, EIA comparison and fuel economy alerts."""
import io
import json
import time
from datetime import date, timedelta

import pytest

from app import db
from app.models import AppSettings, FuelLog, FuelStation, VehicleRecall


def _log(vehicle, user, odometer, volume, days_ago, full=True, price=1.5, station=None):
    log = FuelLog(vehicle_id=vehicle.id, user_id=user.id, date=date.today() - timedelta(days=days_ago),
                  odometer=odometer, volume=volume, price_per_unit=price,
                  total_cost=round(volume * price, 2), is_full_tank=full, station=station)
    db.session.add(log)
    db.session.commit()
    return log


# -- security header -----------------------------------------------------------

def test_geolocation_allowed_for_own_pages(client):
    assert 'geolocation=(self)' in client.get('/auth/login').headers['Permissions-Policy']


# -- quick fuel: same-as-last, nearest station, scan -----------------------------

def test_quick_page_carries_last_fill_and_station_coordinates(auth_client, sample_vehicle, test_user):
    station = FuelStation(user_id=test_user.id, name='Casey Main St', latitude=41.88, longitude=-87.63)
    db.session.add(station)
    db.session.commit()
    _log(sample_vehicle, test_user, 1000, 40, 3, station='Casey Main St')

    html = auth_client.get(f'/fuel/quick?vehicle_id={sample_vehicle.id}').get_data(as_text=True)
    assert 'data-same-as-last' in html
    assert 'data-last-fill=' in html and 'Casey Main St' in html
    assert 'data-lat="41.88"' in html and 'data-lon="-87.63"' in html
    assert 'enctype="multipart/form-data"' in html


def test_quick_post_keeps_fuel_type_from_same_as_last(auth_client, sample_vehicle):
    auth_client.post('/fuel/quick', data={
        'vehicle_id': sample_vehicle.id, 'odometer': '1500', 'volume': '30',
        'price_per_unit': '1.6', 'is_full_tank': 'on', 'fuel_type': 'petrol', 'fuel_grade': '',
    })
    log = FuelLog.query.filter_by(vehicle_id=sample_vehicle.id).one()
    assert log.fuel_type == 'petrol'


def test_quick_post_attaches_receipt_photo(auth_client, sample_vehicle, app):
    data = {
        'vehicle_id': str(sample_vehicle.id), 'odometer': '1500', 'volume': '30',
        'price_per_unit': '1.6', 'is_full_tank': 'on',
        'receipt': (io.BytesIO(b'\x89PNG fake'), 'receipt.png'),
    }
    auth_client.post('/fuel/quick', data=data, content_type='multipart/form-data')
    log = FuelLog.query.filter_by(vehicle_id=sample_vehicle.id).one()
    assert log.attachments.count() == 1


def test_scan_endpoint_returns_figures(auth_client, monkeypatch):
    from app.services import receipt_ocr
    monkeypatch.setattr(receipt_ocr, 'scan_receipt', lambda data: {
        'volume': 11.482, 'price_per_unit': 2.899, 'total_cost': 33.29, 'confidence': 'high', 'text': '...'})
    resp = auth_client.post('/fuel/quick/scan', data={'receipt': (io.BytesIO(b'img'), 'r.jpg')},
                            content_type='multipart/form-data')
    assert resp.status_code == 200
    assert resp.get_json() == {'volume': 11.482, 'price_per_unit': 2.899, 'total_cost': 33.29,
                               'confidence': 'high'}


def test_scan_endpoint_reports_errors(auth_client, monkeypatch):
    from app.services import receipt_ocr

    def boom(data):
        raise receipt_ocr.ReceiptScanError('Receipt scanning is not installed on this server.')
    monkeypatch.setattr(receipt_ocr, 'scan_receipt', boom)
    resp = auth_client.post('/fuel/quick/scan', data={'receipt': (io.BytesIO(b'img'), 'r.jpg')},
                            content_type='multipart/form-data')
    assert resp.status_code == 422 and 'not installed' in resp.get_json()['error']


def test_scan_endpoint_needs_a_file(auth_client):
    assert auth_client.post('/fuel/quick/scan').status_code == 400


# -- VIN lookup ----------------------------------------------------------------

def test_vin_lookup_route(auth_client, monkeypatch):
    from app.services import nhtsa
    monkeypatch.setattr(nhtsa, 'decode_vin', lambda vin: {'vin': vin, 'make': 'Ford', 'model': 'F-150',
                                                          'year': 2019, 'fuel_type': 'petrol'})
    resp = auth_client.get('/vehicles/vin-lookup?vin=1FTEW1E45KFA12345')
    assert resp.get_json()['make'] == 'Ford'


def test_vin_lookup_route_error(auth_client):
    resp = auth_client.get('/vehicles/vin-lookup?vin=short')
    assert resp.status_code == 422 and 'error' in resp.get_json()


def test_vehicle_form_has_vin_button(auth_client):
    assert b'data-vin-lookup' in auth_client.get('/vehicles/new').data


# -- recalls ---------------------------------------------------------------------

RECALL = {'campaign': '23V123000', 'component': 'BRAKES', 'summary': 'Brake line may leak.',
          'consequence': 'Crash risk.', 'remedy': 'Dealer replaces line.',
          'report_date': date(2023, 3, 6), 'park_it': False, 'park_outside': False}


@pytest.fixture
def us_user(test_user):
    test_user.currency = 'USD'
    db.session.commit()
    return test_user


def test_recall_check_stores_and_shows_recalls(auth_client, sample_vehicle, us_user, monkeypatch):
    from app.services import nhtsa
    monkeypatch.setattr(nhtsa, 'fetch_recalls', lambda make, model, year: [dict(RECALL)])

    page = auth_client.get(f'/vehicles/{sample_vehicle.id}').get_data(as_text=True)
    assert 'data-recalls-section' in page and 'Not checked yet' in page

    auth_client.post(f'/vehicles/{sample_vehicle.id}/recalls/check')
    recall = VehicleRecall.query.filter_by(vehicle_id=sample_vehicle.id).one()
    assert recall.campaign == '23V123000'

    page = auth_client.get(f'/vehicles/{sample_vehicle.id}').get_data(as_text=True)
    assert '23V123000' in page and 'Brake line may leak.' in page

    # A second check does not duplicate it
    auth_client.post(f'/vehicles/{sample_vehicle.id}/recalls/check')
    assert VehicleRecall.query.filter_by(vehicle_id=sample_vehicle.id).count() == 1


def test_recall_can_be_dismissed(auth_client, sample_vehicle, us_user):
    r = VehicleRecall(vehicle_id=sample_vehicle.id, **RECALL)
    db.session.add(r)
    db.session.commit()
    auth_client.post(f'/vehicles/{sample_vehicle.id}/recalls/{r.id}/dismiss')
    db.session.refresh(r)
    assert r.dismissed is True
    assert sample_vehicle.open_recalls() == []


def test_new_recalls_notify_only_after_first_check(app, sample_vehicle, test_user, monkeypatch):
    from app.services import nhtsa, recalls
    from app.services.notifications import NotificationService
    sent = []
    monkeypatch.setattr(NotificationService, 'send_notification',
                        staticmethod(lambda user, title, message, reminder=None, url=None: sent.append(title)))
    rows = [dict(RECALL)]
    monkeypatch.setattr(nhtsa, 'fetch_recalls', lambda make, model, year: [dict(r) for r in rows])

    recalls.check_vehicle(sample_vehicle)          # baseline: no notification
    assert sent == []
    rows.append({**RECALL, 'campaign': '24V999000', 'park_it': True})
    new = recalls.check_vehicle(sample_vehicle)
    assert [r.campaign for r in new] == ['24V999000']
    assert sent and sent[0].startswith('URGENT recall')


def test_scheduled_recall_check_respects_setting_and_daily_limit(app, sample_vehicle, monkeypatch):
    from app.services import nhtsa, recalls
    calls = []
    monkeypatch.setattr(nhtsa, 'fetch_recalls', lambda *a: calls.append(a) or [])
    assert recalls.check_all_if_due() is None and calls == []      # off by default
    AppSettings.set(recalls.SETTING_ENABLED, 'true')
    assert recalls.check_all_if_due()['vehicles'] == 1
    assert recalls.check_all_if_due() is None                        # not again today
    assert len(calls) == 1


def test_deleting_vehicle_deletes_its_recalls(auth_client, sample_vehicle, test_user):
    db.session.add(VehicleRecall(vehicle_id=sample_vehicle.id, **RECALL))
    db.session.commit()
    auth_client.post(f'/vehicles/{sample_vehicle.id}/delete')
    assert VehicleRecall.query.count() == 0


# -- EIA comparison ----------------------------------------------------------------

def _seed_eia(region='YORD', price=3.00):
    from app.services import eia_prices
    AppSettings.set(eia_prices.SETTING_KEY, 'test-key')
    AppSettings.set(eia_prices.SETTING_REGION, region)
    AppSettings.set(eia_prices.SETTING_CACHE, json.dumps({f'{region}:EPMR': {
        'price': price, 'period': '2026-11-23', 'region': region, 'product': 'EPMR',
        'fetched_at': time.time()}}))


def test_price_comparison_flash_after_quick_fill(auth_client, sample_vehicle, us_user):
    us_user.volume_unit = 'us_gal'
    db.session.commit()
    _seed_eia(price=3.00)
    resp = auth_client.post('/fuel/quick', data={
        'vehicle_id': sample_vehicle.id, 'odometer': '1500', 'volume': '10',
        'price_per_unit': '2.85', 'is_full_tank': 'on'}, follow_redirects=True)
    html = resp.get_data(as_text=True)
    assert 'below the Chicago average' in html


def test_quick_page_shows_area_average(auth_client, sample_vehicle, us_user):
    _seed_eia(price=3.00)
    html = auth_client.get('/fuel/quick').get_data(as_text=True)
    assert 'data-avg=' in html and 'Chicago' in html


def test_no_comparison_for_non_usd_accounts(auth_client, sample_vehicle, test_user):
    _seed_eia(price=3.00)  # test_user works in GBP
    resp = auth_client.post('/fuel/quick', data={
        'vehicle_id': sample_vehicle.id, 'odometer': '1500', 'volume': '10',
        'price_per_unit': '2.85', 'is_full_tank': 'on'}, follow_redirects=True)
    assert 'Chicago average' not in resp.get_data(as_text=True)


def test_us_services_settings_saved_by_admin(admin_client, monkeypatch):
    from app.services import eia_prices
    monkeypatch.setattr(eia_prices, 'fetch_latest', lambda key, region, product, http=None: {
        'price': 3.1, 'period': '2026-11-23', 'region': region, 'product': product})
    admin_client.post('/auth/us-services-settings', data={
        'recalls_enabled': 'on', 'eia_api_key': 'abc', 'eia_region': 'YORD'})
    assert AppSettings.get('nhtsa_recalls_enabled') == 'true'
    assert AppSettings.get('eia_api_key') == 'abc'
    assert AppSettings.get('eia_region') == 'YORD'


def test_us_services_settings_admin_only(auth_client):
    resp = auth_client.post('/auth/us-services-settings', data={'recalls_enabled': 'on'})
    assert resp.status_code in (302, 403)
    assert AppSettings.get('nhtsa_recalls_enabled') != 'true'


# -- fuel economy alerts --------------------------------------------------------

def _steady_history(vehicle, user):
    # 500 km per tank on 40 L = 8 L/100km, four times over
    for i, odo in enumerate((1000, 1500, 2000, 2500, 3000)):
        _log(vehicle, user, odo, 40, 30 - i)


def test_economy_drop_alerts(auth_client, sample_vehicle, test_user, monkeypatch):
    from app.services.notifications import NotificationService
    sent = []
    monkeypatch.setattr(NotificationService, 'send_notification',
                        staticmethod(lambda user, title, message, reminder=None, url=None: sent.append(title)))
    _steady_history(sample_vehicle, test_user)
    resp = auth_client.post('/fuel/quick', data={
        'vehicle_id': sample_vehicle.id, 'odometer': '3500', 'volume': '50',   # 10 L/100km, 25% worse
        'price_per_unit': '1.5', 'is_full_tank': 'on'}, follow_redirects=True)
    assert 'fuel economy down 25%' in resp.get_data(as_text=True)
    assert sent and 'fuel economy down' in sent[0]


def test_normal_tank_does_not_alert(auth_client, sample_vehicle, test_user):
    _steady_history(sample_vehicle, test_user)
    resp = auth_client.post('/fuel/quick', data={
        'vehicle_id': sample_vehicle.id, 'odometer': '3500', 'volume': '41',
        'price_per_unit': '1.5', 'is_full_tank': 'on'}, follow_redirects=True)
    assert 'fuel economy down' not in resp.get_data(as_text=True)


def test_economy_alert_can_be_turned_off(auth_client, sample_vehicle, test_user):
    test_user.economy_alert_threshold = 0
    db.session.commit()
    _steady_history(sample_vehicle, test_user)
    resp = auth_client.post('/fuel/quick', data={
        'vehicle_id': sample_vehicle.id, 'odometer': '3500', 'volume': '60',
        'price_per_unit': '1.5', 'is_full_tank': 'on'}, follow_redirects=True)
    assert 'fuel economy down' not in resp.get_data(as_text=True)


def test_economy_threshold_saved_from_settings(auth_client, test_user):
    auth_client.post('/auth/notifications', data={'notification_method': 'email',
                                                  'reminder_days_before': '7',
                                                  'economy_alert_threshold': '20'})
    db.session.refresh(test_user)
    assert test_user.economy_alert_threshold == 20
