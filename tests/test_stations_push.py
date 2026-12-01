"""Find my station, saving a looked-up station, push subscriptions and the inbox."""
import json
from datetime import date
import sys
import types

import pytest

from app import db
from app.models import FuelLog, FuelPriceHistory, FuelStation, InAppNotification, PushSubscription


# -- Find my station ---------------------------------------------------------------

def test_nearby_needs_coordinates(auth_client):
    assert auth_client.get('/stations/nearby').status_code == 400


def test_nearby_returns_candidates(auth_client, monkeypatch):
    from app.services import station_lookup as sl
    sl._cache.clear()
    monkeypatch.setattr(sl, 'osm_nearby', lambda lat, lon, http=None: [{
        'source': 'openstreetmap', 'external_id': 'node/1', 'name': "Casey's", 'brand': "Casey's",
        'address': '12 Main St', 'city': 'Chicago', 'postcode': '60601',
        'lat': lat + 0.0002, 'lon': lon, 'prices': {}}])
    data = auth_client.get('/stations/nearby?lat=41.88&lon=-87.63').get_json()
    assert data['auto'] == 0
    assert data['candidates'][0]['name'] == "Casey's"
    assert data['candidates'][0]['saved_station_id'] is None


def test_quick_fill_saves_a_new_station_from_lookup(auth_client, sample_vehicle):
    payload = {'name': "Casey's", 'brand': "Casey's", 'address': '12 Main St', 'city': 'Chicago',
               'postcode': '60601', 'lat': 41.8802, 'lon': -87.63, 'source': 'google_places',
               'external_id': 'ChIJabc'}
    auth_client.post('/fuel/quick', data={
        'vehicle_id': sample_vehicle.id, 'odometer': '1500', 'volume': '10',
        'price_per_unit': '2.899', 'is_full_tank': 'on', 'station': "Casey's",
        'new_station': json.dumps(payload)})
    station = FuelStation.query.filter_by(name="Casey's").one()
    assert station.address == '12 Main St' and station.latitude == pytest.approx(41.8802)
    assert station.price_source == 'google_places' and station.external_id == 'ChIJabc'
    assert FuelPriceHistory.query.filter_by(station_id=station.id).count() == 1

    # Picking the same place again reuses it instead of duplicating
    auth_client.post('/fuel/quick', data={
        'vehicle_id': sample_vehicle.id, 'odometer': '1900', 'volume': '10',
        'price_per_unit': '2.95', 'is_full_tank': 'on', 'station': "Casey's",
        'new_station': json.dumps(payload)})
    assert FuelStation.query.filter_by(name="Casey's").count() == 1


def test_bad_new_station_payload_is_ignored(auth_client, sample_vehicle):
    auth_client.post('/fuel/quick', data={
        'vehicle_id': sample_vehicle.id, 'odometer': '1500', 'volume': '10',
        'price_per_unit': '2.9', 'is_full_tank': 'on', 'new_station': '{not json'})
    assert FuelLog.query.count() == 1 and FuelStation.query.count() == 0


def test_quick_page_has_find_my_station(auth_client, sample_vehicle):
    html = auth_client.get('/fuel/quick').get_data(as_text=True)
    assert 'data-nearest-station' in html and 'data-station-choices' in html and 'name="new_station"' in html


def test_station_form_lookup_button(auth_client):
    assert b'data-station-location' in auth_client.get('/stations/new').data


def test_admin_can_save_google_key(admin_client):
    from app.models import AppSettings
    admin_client.post('/auth/us-services-settings', data={'google_places_api_key': 'gkey', 'eia_region': 'NUS'})
    assert AppSettings.get('google_places_api_key') == 'gkey'


# -- push ------------------------------------------------------------------------

SUB = {'endpoint': 'https://web.push.apple.com/QGuQyavXutnMei',
       'keys': {'p256dh': 'BNcRdreALRFXTkOOUHK1EtK2wtaz5Ry4YfYCA_0QTpQtUbVlUls0VJXg7A8u-Ts1XbjhazAkj7I99e8QcYP7DkM',
                'auth': 'tBHItJI5svbpez7KI4CCXg'}}


@pytest.fixture
def fake_webpush(monkeypatch):
    sent = []

    class WebPushException(Exception):
        def __init__(self, msg, response=None):
            super().__init__(msg)
            self.response = response

    def webpush(subscription_info, data, vapid_private_key, vapid_claims, ttl, timeout):
        if 'gone' in subscription_info['endpoint']:
            raise WebPushException('gone', response=types.SimpleNamespace(status_code=410))
        sent.append({'endpoint': subscription_info['endpoint'], 'data': json.loads(data),
                     'sub': vapid_claims['sub']})

    module = types.ModuleType('pywebpush')
    module.webpush = webpush
    module.WebPushException = WebPushException
    monkeypatch.setitem(sys.modules, 'pywebpush', module)
    return sent


def test_push_key_is_generated_once(auth_client):
    first = auth_client.get('/auth/push/key').get_json()['publicKey']
    assert first == auth_client.get('/auth/push/key').get_json()['publicKey']
    assert len(first) > 80


def test_subscribe_test_and_unsubscribe(auth_client, test_user, fake_webpush):
    assert auth_client.post('/auth/push/subscribe', json=SUB).status_code == 200
    assert PushSubscription.query.filter_by(user_id=test_user.id).count() == 1
    # Subscribing the same device again updates rather than duplicates
    auth_client.post('/auth/push/subscribe', json=SUB)
    assert PushSubscription.query.count() == 1

    resp = auth_client.post('/auth/push/test')
    assert resp.status_code == 200 and fake_webpush[0]['endpoint'] == SUB['endpoint']
    assert fake_webpush[0]['sub'].startswith('mailto:')

    auth_client.post('/auth/push/unsubscribe', json={'endpoint': SUB['endpoint']})
    assert PushSubscription.query.count() == 0


def test_subscribe_rejects_incomplete(auth_client):
    assert auth_client.post('/auth/push/subscribe', json={'endpoint': 'http://x'}).status_code == 400


def test_expired_subscription_is_removed(app, test_user, fake_webpush):
    from app.services import push
    db.session.add(PushSubscription(user_id=test_user.id, endpoint='https://push.example/gone',
                                    p256dh='x', auth='y'))
    db.session.commit()
    assert push.send_to_user(test_user, 'T', 'M') == 0
    assert PushSubscription.query.count() == 0


# -- notifications: inbox + push alongside the chosen method ---------------------

def test_send_notification_fills_inbox_and_pushes(app, test_user, fake_webpush):
    from app.services.notifications import NotificationService
    test_user.notification_method = 'push'
    db.session.add(PushSubscription(user_id=test_user.id, endpoint=SUB['endpoint'],
                                    p256dh=SUB['keys']['p256dh'], auth=SUB['keys']['auth']))
    db.session.commit()
    ok, _msg = NotificationService.send_notification(test_user, 'Recall', 'Brakes', url='/vehicles/1')
    assert ok is True
    note = InAppNotification.query.filter_by(user_id=test_user.id).one()
    assert note.title == 'Recall' and note.url == '/vehicles/1'
    assert fake_webpush[0]['data'] == {'title': 'Recall', 'body': 'Brakes', 'url': '/vehicles/1',
                                       'badge': 1, 'tag': None}


def test_bell_shows_unread_and_inbox_marks_read(auth_client, test_user):
    db.session.add(InAppNotification(user_id=test_user.id, title='Hello', message='World'))
    db.session.commit()
    html = auth_client.get('/dashboard').get_data(as_text=True)
    assert 'data-notification-bell' in html and 'Notifications (1)' in html
    page = auth_client.get('/auth/notifications/inbox').get_data(as_text=True)
    assert 'Hello' in page and 'World' in page
    assert InAppNotification.unread_count(test_user.id) == 0
    auth_client.post('/auth/notifications/clear')
    assert InAppNotification.query.count() == 0


def test_settings_page_has_push_card(auth_client):
    html = auth_client.get('/auth/settings').get_data(as_text=True)
    assert 'data-push-card' in html and 'value="push"' in html


# -- recognising saved stations and merging duplicates ---------------------------------

def test_find_my_station_adds_location_to_saved_station(auth_client, sample_vehicle, test_user):
    saved = FuelStation(user_id=test_user.id, name="Casey's General Store")   # no location
    db.session.add(saved)
    db.session.commit()
    payload = {'saved_station_id': saved.id, 'name': "Casey's", 'address': '12 Main St',
               'city': 'Chicago', 'lat': 41.8802, 'lon': -87.63, 'source': 'openstreetmap',
               'external_id': 'node/1'}
    auth_client.post('/fuel/quick', data={
        'vehicle_id': sample_vehicle.id, 'odometer': '1500', 'volume': '10', 'price_per_unit': '2.9',
        'is_full_tank': 'on', 'station_id': saved.id, 'station': saved.name,
        'new_station': json.dumps(payload)})
    assert FuelStation.query.count() == 1
    db.session.refresh(saved)
    assert saved.latitude == pytest.approx(41.8802) and saved.address == '12 Main St'
    assert saved.name == "Casey's General Store"                               # name kept


def test_new_pick_reuses_saved_station_with_same_address(auth_client, sample_vehicle, test_user):
    saved = FuelStation(user_id=test_user.id, name='My usual', address='500 West Madison Street')
    db.session.add(saved)
    db.session.commit()
    payload = {'name': 'Mobil', 'address': '500 W Madison St', 'lat': 41.88, 'lon': -87.64,
               'source': 'openstreetmap', 'external_id': 'node/9'}
    auth_client.post('/fuel/quick', data={
        'vehicle_id': sample_vehicle.id, 'odometer': '1500', 'volume': '10', 'price_per_unit': '2.9',
        'is_full_tank': 'on', 'new_station': json.dumps(payload)})
    assert FuelStation.query.count() == 1
    assert FuelPriceHistory.query.filter_by(station_id=saved.id).count() == 1


def test_nearby_matches_saved_station_without_location(auth_client, test_user, monkeypatch):
    from app.services import station_lookup as sl
    sl._cache.clear()
    db.session.add(FuelStation(user_id=test_user.id, name="Casey's"))
    db.session.commit()
    monkeypatch.setattr(sl, 'osm_nearby', lambda lat, lon, http=None: [{
        'source': 'openstreetmap', 'external_id': 'node/1', 'name': "Casey's General Store",
        'brand': "Casey's", 'address': None, 'city': None, 'postcode': None,
        'lat': lat + 0.0002, 'lon': lon, 'prices': {}}])
    c = auth_client.get('/stations/nearby?lat=41.88&lon=-87.63').get_json()['candidates'][0]
    assert c['saved_station_id'] is not None and c['adds_location'] is True and c['name'] == "Casey's"


def test_merge_moves_prices_and_fill_ups(auth_client, sample_vehicle, test_user):
    keep = FuelStation(user_id=test_user.id, name="Casey's", times_used=3)
    drop = FuelStation(user_id=test_user.id, name="Casey's #2154", address='12 Main St',
                       latitude=41.88, longitude=-87.63, times_used=1, is_favorite=True)
    db.session.add_all([keep, drop])
    db.session.commit()
    log = FuelLog(vehicle_id=sample_vehicle.id, user_id=test_user.id, date=date.today(), odometer=1000,
                  volume=10, price_per_unit=2.9, total_cost=29, station="Casey's #2154")
    db.session.add(log)
    db.session.commit()
    db.session.add(FuelPriceHistory(station_id=drop.id, user_id=test_user.id, date=date.today(),
                                    fuel_type='petrol', price_per_unit=2.9, fuel_log_id=log.id))
    db.session.commit()
    keep_id, drop_id = keep.id, drop.id

    page = auth_client.get('/stations/').get_data(as_text=True)
    assert 'data-station-duplicates' in page

    auth_client.post(f'/stations/{drop_id}/merge', data={'into_id': keep_id})
    assert db.session.get(FuelStation, drop_id) is None
    kept = db.session.get(FuelStation, keep_id)
    assert kept.address == '12 Main St' and kept.latitude == pytest.approx(41.88)
    assert kept.times_used == 4 and kept.is_favorite is True
    assert FuelPriceHistory.query.filter_by(station_id=keep_id).count() == 1
    db.session.refresh(log)
    assert log.station == "Casey's"


def test_merge_into_itself_is_refused(auth_client, test_user):
    s = FuelStation(user_id=test_user.id, name='Solo')
    db.session.add(s)
    db.session.commit()
    auth_client.post(f'/stations/{s.id}/merge', data={'into_id': s.id})
    assert db.session.get(FuelStation, s.id) is not None


def test_edit_page_offers_merge(auth_client, test_user):
    a = FuelStation(user_id=test_user.id, name='Shell')
    b = FuelStation(user_id=test_user.id, name='Shell Main St')
    db.session.add_all([a, b])
    db.session.commit()
    html = auth_client.get(f'/stations/{a.id}/edit').get_data(as_text=True)
    assert 'data-station-merge' in html and 'looks like a match' in html


def test_merge_moves_the_map_link(auth_client, test_user):
    """The price-source link is unique per user: it must move, not clash (500 on merge)."""
    keep = FuelStation(user_id=test_user.id, name="Casey's", times_used=5)
    drop = FuelStation(user_id=test_user.id, name="Casey's", latitude=41.88, longitude=-87.63,
                       price_source='google_places', external_id='ChIJabc')
    db.session.add_all([keep, drop])
    db.session.commit()
    keep_id, drop_id = keep.id, drop.id
    resp = auth_client.post(f'/stations/{drop_id}/merge', data={'into_id': keep_id})
    assert resp.status_code == 302
    kept = db.session.get(FuelStation, keep_id)
    assert db.session.get(FuelStation, drop_id) is None
    assert (kept.price_source, kept.external_id) == ('google_places', 'ChIJabc')


def test_merge_keeps_targets_own_map_link(auth_client, test_user):
    keep = FuelStation(user_id=test_user.id, name='Shell', price_source='google_places', external_id='A')
    drop = FuelStation(user_id=test_user.id, name='Shell', price_source='google_places', external_id='B')
    db.session.add_all([keep, drop])
    db.session.commit()
    keep_id = keep.id
    assert auth_client.post(f'/stations/{drop.id}/merge', data={'into_id': keep_id}).status_code == 302
    assert db.session.get(FuelStation, keep_id).external_id == 'A'
