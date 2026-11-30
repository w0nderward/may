"""Unit tests for station lookup and push key handling (no database)."""
from types import SimpleNamespace

import pytest

from app.services import push, station_lookup as sl


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(str(self.status_code))


class FakeHttp:
    def __init__(self, body, status=200):
        self.body, self.status, self.calls = body, status, []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return FakeResponse(self.status, self.body)


@pytest.fixture(autouse=True)
def clear_cache():
    sl._cache.clear()
    yield
    sl._cache.clear()


HOME = (41.8800, -87.6300)


def _osm(elements):
    return FakeHttp({'elements': elements})


def _el(i, lat, lon, **tags):
    return {'type': 'node', 'id': i, 'lat': lat, 'lon': lon, 'tags': {'amenity': 'fuel', **tags}}


def test_osm_parsing():
    http = _osm([_el(1, 41.8801, -87.6300, name="Casey's", brand="Casey's",
                     **{'addr:housenumber': '12', 'addr:street': 'Main St', 'addr:city': 'Chicago',
                        'addr:postcode': '60601'})])
    [c] = sl.osm_nearby(*HOME, http=http)
    assert c['name'] == "Casey's" and c['address'] == '12 Main St'
    assert c['city'] == 'Chicago' and c['postcode'] == '60601'
    assert c['external_id'] == 'node/1' and c['prices'] == {}
    assert 'amenity"="fuel' in http.calls[0][1]['data']['data']


def test_osm_way_uses_center_and_brand_as_name():
    way = {'type': 'way', 'id': 7, 'center': {'lat': 41.88, 'lon': -87.63}, 'tags': {'brand': 'Shell'}}
    [c] = sl.osm_nearby(*HOME, http=_osm([way]))
    assert c['name'] == 'Shell' and c['lat'] == 41.88


def test_google_parsing_with_prices():
    body = {'places': [{
        'id': 'ChIJabc', 'displayName': {'text': 'Shell'},
        'location': {'latitude': 41.8802, 'longitude': -87.6301},
        'addressComponents': [
            {'longText': '100', 'shortText': '100', 'types': ['street_number']},
            {'longText': 'North State Street', 'shortText': 'N State St', 'types': ['route']},
            {'longText': 'Chicago', 'shortText': 'Chicago', 'types': ['locality', 'political']},
            {'longText': '60602', 'shortText': '60602', 'types': ['postal_code']},
        ],
        'fuelOptions': {'fuelPrices': [
            {'type': 'REGULAR_UNLEADED', 'price': {'currencyCode': 'USD', 'units': '2', 'nanos': 899000000},
             'updateTime': '2026-11-30T07:00:00Z'},
            {'type': 'DIESEL', 'price': {'currencyCode': 'USD', 'units': '3', 'nanos': 590000000}},
        ]},
    }]}
    http = FakeHttp(body)
    [c] = sl.google_nearby(*HOME, 'KEY', http=http)
    assert c['address'] == '100 N State St' and c['city'] == 'Chicago' and c['postcode'] == '60602'
    assert c['prices'] == {'regular': 2.899, 'diesel': 3.59}
    headers = http.calls[0][1]['headers']
    assert headers['X-Goog-Api-Key'] == 'KEY' and 'fuelOptions' in headers['X-Goog-FieldMask']


def test_google_error_is_reported():
    with pytest.raises(sl.LookupError_, match='refused'):
        sl.google_nearby(*HOME, 'BAD', http=FakeHttp({'error': {'message': 'API key not valid'}}, status=400))


def test_clear_nearest_is_auto_picked():
    http = _osm([_el(1, 41.88020, -87.6300, name='Near'),     # ~22 m
                 _el(2, 41.88300, -87.6300, name='Far')])     # ~330 m
    result = sl.find_nearby(*HOME, http=http)
    assert result['auto'] == 0 and result['candidates'][0]['name'] == 'Near'


def test_ambiguous_stations_ask_the_user():
    http = _osm([_el(1, 41.88030, -87.6300, name='A'),        # ~33 m
                 _el(2, 41.87960, -87.6300, name='B')])       # ~44 m
    result = sl.find_nearby(*HOME, http=http)
    assert result['auto'] is None and len(result['candidates']) == 2


def test_saved_station_is_matched_and_supplies_last_price():
    saved = SimpleNamespace(id=5, name='My Casey', latitude=41.88021, longitude=-87.63001,
                            external_id=None, brand=None, address=None, city=None, postcode=None)
    http = _osm([_el(1, 41.88020, -87.6300, name="Casey's")])
    result = sl.find_nearby(*HOME, saved_stations=[saved], last_prices={5: {'regular': 2.95}}, http=http)
    c = result['candidates'][0]
    assert c['saved_station_id'] == 5 and c['name'] == 'My Casey'
    assert c['prices'] == {'regular': 2.95} and c['price_origin'] == 'last_paid'
    assert len(result['candidates']) == 1


def test_google_failure_falls_back_to_osm(monkeypatch):
    def boom(*a, **k):
        raise sl.LookupError_('Google Places refused the request: billing')
    monkeypatch.setattr(sl, 'google_nearby', boom)
    http = _osm([_el(1, 41.88020, -87.6300, name='OSM station')])
    result = sl.find_nearby(*HOME, google_key='K', http=http)
    assert result['source'] == 'openstreetmap' and result['candidates'][0]['name'] == 'OSM station'
    assert 'billing' in result['warning']


def test_price_for_vehicle_fuel():
    c = {'prices': {'regular': 2.9, 'premium': 3.6, 'diesel': 3.5}}
    assert sl.price_for(c, 'petrol') == 2.9
    assert sl.price_for(c, 'petrol', 'Premium 93') == 3.6
    assert sl.price_for(c, 'diesel') == 3.5


def test_vapid_keys_round_trip():
    import base64
    from cryptography.hazmat.primitives import serialization
    pem, public = push.generate_keys()
    raw_public = base64.urlsafe_b64decode(public + '=' * (-len(public) % 4))
    assert len(raw_public) == 65 and raw_public[0] == 4          # uncompressed P-256 point
    private = push._private_raw_b64(pem)
    scalar = int.from_bytes(base64.urlsafe_b64decode(private + '=' * (-len(private) % 4)), 'big')
    key = serialization.load_pem_private_key(pem.encode(), None)
    assert scalar == key.private_numbers().private_value
