"""Unit tests for the receipt parser, NHTSA and EIA clients (no database)."""
from datetime import date

import pytest

from app.services import eia_prices, nhtsa
from app.services.receipt_ocr import parse_receipt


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
    def __init__(self, responder):
        self.responder = responder
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        return self.responder(url, params or {})


# -- receipt parsing ---------------------------------------------------------

US_RECEIPT = """
CASEY'S GENERAL STORE #1234
11/29/2026 08:14
PUMP # 07
REGULAR
GALLONS 11.482
PRICE/GAL $2.899
FUEL SALE $33.29
TOTAL $33.29
VISA ****1234
"""

COMPACT_RECEIPT = """
SHELL
Pump 3  UNLEADED
12.104 G @ $3.159/G
SUBTOTAL 38.24
TAX 0.00
TOTAL     38.24
"""

LITRE_RECEIPT = """
ESSO
Volume 41.23 L
Price 1.459 /L
Amount 60.15
"""


def test_parses_a_typical_us_receipt():
    r = parse_receipt(US_RECEIPT)
    assert r['volume'] == pytest.approx(11.482)
    assert r['price_per_unit'] == pytest.approx(2.899)
    assert r['total_cost'] == pytest.approx(33.29)
    assert r['confidence'] == 'high'


def test_parses_at_sign_format_and_ignores_subtotal_and_tax():
    r = parse_receipt(COMPACT_RECEIPT)
    assert r['volume'] == pytest.approx(12.104)
    assert r['price_per_unit'] == pytest.approx(3.159)
    assert r['total_cost'] == pytest.approx(38.24)


def test_parses_litres():
    r = parse_receipt(LITRE_RECEIPT)
    assert r['volume'] == pytest.approx(41.23)
    assert r['price_per_unit'] == pytest.approx(1.459)
    assert r['total_cost'] == pytest.approx(60.15)


def test_derives_price_when_missing():
    r = parse_receipt("GALLONS 10.000\nTOTAL $30.00\n")
    assert r['price_per_unit'] == pytest.approx(3.0)


def test_ocr_letter_o_in_numbers_is_fixed():
    r = parse_receipt("GALLONS 1O.5OO\nPRICE/GAL $3.OOO\nTOTAL $31.50\n")
    assert r['volume'] == pytest.approx(10.5)
    assert r['total_cost'] == pytest.approx(31.5)


def test_nothing_found_returns_low_confidence_only():
    assert parse_receipt("THANK YOU FOR SHOPPING") == {'confidence': 'low'}


# -- NHTSA -------------------------------------------------------------------

def test_decode_vin_maps_fields():
    body = {'Results': [{
        'ErrorCode': '0', 'Make': 'FORD', 'Model': 'F-150', 'ModelYear': '2019',
        'Trim': 'XLT', 'FuelTypePrimary': 'Gasoline', 'DisplacementL': '3.5',
        'ElectrificationLevel': '', 'BodyClass': 'Pickup',
    }]}
    http = FakeHttp(lambda url, params: FakeResponse(200, body))
    d = nhtsa.decode_vin('1ftew1e4-5kfa12345', http=http)
    assert d['vin'] == '1FTEW1E45KFA12345'
    assert d['make'] == 'Ford' and d['model'] == 'F-150' and d['year'] == 2019
    assert d['fuel_type'] == 'petrol' and d['engine'] == '3.5 L'


def test_decode_vin_hybrid_and_electric():
    assert nhtsa._fuel_type('Gasoline', 'Electric', 'Strong HEV (Hybrid Electric Vehicle)') == 'hybrid'
    assert nhtsa._fuel_type('Gasoline', 'Electric', 'PHEV (Plug-in Hybrid Electric Vehicle)') == 'plugin_hybrid'
    assert nhtsa._fuel_type('Electric', '', 'BEV (Battery Electric Vehicle)') == 'electric'
    assert nhtsa._fuel_type('Diesel', '', '') == 'diesel'
    assert nhtsa._fuel_type('Flexible Fuel Vehicle (FFV)', 'Ethanol (E85)', '') == 'e85'


def test_decode_vin_rejects_bad_input():
    with pytest.raises(nhtsa.NHTSAError):
        nhtsa.decode_vin('TOO-SHORT', http=FakeHttp(lambda u, p: None))
    with pytest.raises(nhtsa.NHTSAError):
        nhtsa.decode_vin('1FTEW1E45KFA1234O', http=FakeHttp(lambda u, p: None))  # O not allowed


def test_decode_vin_unknown():
    body = {'Results': [{'ErrorCode': '7', 'ErrorText': 'Manufacturer is not registered', 'Make': ''}]}
    with pytest.raises(nhtsa.NHTSAError, match='not registered'):
        nhtsa.decode_vin('1FTEW1E45KFA12345', http=FakeHttp(lambda u, p: FakeResponse(200, body)))


def test_recalls_fall_back_to_first_word_of_model():
    def respond(url, params):
        if params['model'] == 'F-150':
            return FakeResponse(200, {'Count': 1, 'results': [{
                'NHTSACampaignNumber': '23V123000', 'Component': 'BRAKES', 'Summary': 's',
                'Consequence': 'c', 'Remedy': 'r', 'ReportReceivedDate': '06/03/2023',
                'parkIt': False, 'parkOutSide': True,
            }]})
        return FakeResponse(200, {'Count': 0, 'results': []})
    http = FakeHttp(respond)
    rows = nhtsa.fetch_recalls('Ford', 'F-150 XLT SuperCrew', 2019, http=http)
    assert [c[1]['model'] for c in http.calls] == ['F-150 XLT SuperCrew', 'F-150']
    assert rows[0]['campaign'] == '23V123000'
    assert rows[0]['report_date'] == date(2023, 3, 6)  # day/month/year
    assert rows[0]['park_outside'] is True


def test_recalls_need_make_model_year():
    assert nhtsa.fetch_recalls('Ford', '', 2019, http=FakeHttp(lambda u, p: None)) == []


# -- EIA ---------------------------------------------------------------------

def test_product_mapping():
    assert eia_prices.product_for('petrol') == 'EPMR'
    assert eia_prices.product_for('petrol', 'premium') == 'EPMP'
    assert eia_prices.product_for('diesel') == 'EPD2D'
    assert eia_prices.product_for('electric') is None


def test_unit_conversion():
    assert eia_prices.per_us_gallon_to('us_gal', 3.0) == 3.0
    assert eia_prices.per_us_gallon_to('L', 3.785411784) == pytest.approx(1.0)
    assert eia_prices.per_us_gallon_to('gal', 3.0) == pytest.approx(3.0 * 4.54609 / 3.785411784)


def test_fetch_latest_parses_v2_response():
    body = {'response': {'data': [{'period': '2026-11-23', 'duoarea': 'YORD',
                                   'product': 'EPMR', 'value': '2.951'}]}}
    http = FakeHttp(lambda url, params: FakeResponse(200, body))
    got = eia_prices.fetch_latest('KEY', 'YORD', 'EPMR', http=http)
    assert got == {'price': 2.951, 'period': '2026-11-23', 'region': 'YORD', 'product': 'EPMR'}
    params = http.calls[0][1]
    assert params['facets[duoarea][]'] == 'YORD' and params['facets[product][]'] == 'EPMR'


def test_fetch_latest_errors():
    with pytest.raises(eia_prices.EIAError, match='key'):
        eia_prices.fetch_latest('BAD', 'NUS', 'EPMR', http=FakeHttp(lambda u, p: FakeResponse(403, {})))
    empty = {'response': {'data': []}}
    with pytest.raises(eia_prices.EIAError, match='no price'):
        eia_prices.fetch_latest('K', 'NUS', 'EPMR', http=FakeHttp(lambda u, p: FakeResponse(200, empty)))
