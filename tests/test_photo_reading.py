"""Reading the odometer and pump display from photos (all on this server)."""
import io
import shutil

import pytest

from app.services import photo_reading as pr


# -- pump: picking volume / price / total from the rows of the display --------------

def test_clean_rows():
    rows = [['33.29'], ['11.482'], ['2.899']]
    assert pr.pump_from_rows(rows) == {'volume': 11.482, 'price_per_unit': 2.899,
                                       'total_cost': 33.29, 'consistent': True}


def test_missing_decimal_points_are_restored():
    found = pr.pump_from_rows([['3329'], ['11482'], ['2899']])
    assert (found['volume'], found['price_per_unit'], found['total_cost']) == (11.482, 2.899, 33.29)


def test_rows_in_any_order():
    found = pr.pump_from_rows([['2.899'], ['33.29'], ['11.482']])
    assert (found['volume'], found['price_per_unit'], found['total_cost']) == (11.482, 2.899, 33.29)


def test_one_misread_digit_is_worked_out_but_flagged():
    found = pr.pump_from_rows([['61.75', '6175'], ['15250'], ['4949']])   # price really 4.049
    assert (found['volume'], found['price_per_unit'], found['total_cost']) == (15.25, 4.049, 61.75)
    assert found['consistent'] is False


def test_short_fragments_are_ignored():
    assert pr.pump_from_rows([['6'], ['194'], ['36']]) == {}


def test_two_rows_guess_volume_and_price():
    found = pr.pump_from_rows([['11482'], ['2899']])
    assert (found['volume'], found['price_per_unit'], found['total_cost']) == (11.482, 2.899, 33.29)
    assert found['consistent'] is False


def test_expected_price_breaks_ties():
    rows = [['33.29'], ['11.482'], ['2.899', '2.809']]
    assert pr.pump_from_rows(rows, expected_price=2.89)['price_per_unit'] == 2.899


def test_near_miss():
    assert pr._near_miss(45.09, 2, ['9999']) is False
    assert pr._near_miss(45.09, 2, ['4589'])           # one digit off
    assert pr._near_miss(45.093, 2, ['45.10'])          # pump rounding


# -- odometer --------------------------------------------------------------------------

def test_odometer_vote_and_label():
    texts = ['TRIPA 312.4mi\nopo a7654mi', '312. 4\n\n0 87654\n\n72\n\n10 42', '000176541', '0 87654']
    assert pr.odometer_from_texts(texts) == {'odometer': 87654.0, 'unit': 'mi'}


def test_odometer_uses_last_reading_to_choose():
    texts = ['10 42 68\n\n87, 701\n\n280', '187 701 11', '87, 701']
    assert pr.odometer_from_texts(texts, last_odometer=87300)['odometer'] == 87701.0


def test_odometer_ignores_clock_temperature_and_trip():
    texts = ['10:42  68°F', 'TRIP A 4521.7', '123456 km', '123456']
    assert pr.odometer_from_texts(texts) == {'odometer': 123456.0, 'unit': 'km'}


def test_odometer_not_found():
    assert pr.odometer_from_texts(['RANGE 280', 'hello']) == {}
    # a reading below the last known odometer is not believable
    assert pr.odometer_from_texts(['50000', '50000'], last_odometer=60000) == {}


# -- end to end on a drawn pump display (needs Tesseract) -------------------------------

SEGMENTS = {'0': 'abcdef', '1': 'bc', '2': 'abdeg', '3': 'abcdg', '4': 'bcfg', '5': 'acdfg',
            '6': 'acdefg', '7': 'abc', '8': 'abcdefg', '9': 'abcdfg'}


def _draw_pump(values):
    from PIL import Image, ImageDraw
    img = Image.new('RGB', (900, 620), (15, 15, 15))
    draw = ImageDraw.Draw(img)
    fg, w, h, t, gap = (255, 90, 40), 60, 110, 13, 22
    for row, text in enumerate(values):
        x, y = 300, 40 + row * 190
        for ch in text:
            if ch == '.':
                draw.rectangle((x - gap + 4, y + h - t, x - gap + 4 + t, y + h), fill=fg)
                continue
            rects = {'a': (x + 4, y, x + w - 4, y + t), 'g': (x + 4, y + h // 2 - t // 2, x + w - 4, y + h // 2 + t // 2),
                     'd': (x + 4, y + h - t, x + w - 4, y + h), 'f': (x, y + 4, x + t, y + h // 2 - 4),
                     'b': (x + w - t, y + 4, x + w, y + h // 2 - 4), 'e': (x, y + h // 2 + 4, x + t, y + h - 4),
                     'c': (x + w - t, y + h // 2 + 4, x + w, y + h - 4)}
            for seg in SEGMENTS[ch]:
                draw.rectangle(rects[seg], fill=fg)
            x += w + gap
    out = io.BytesIO()
    img.save(out, format='JPEG', quality=90)
    return out.getvalue()


@pytest.mark.skipif(shutil.which('tesseract') is None or not pr.ssd_available(),
                    reason='Tesseract or the seven-segment model is not installed')
def test_reads_a_drawn_pump_display():
    found = pr.read_pump(_draw_pump(['33.29', '11.482', '2.899']))
    assert (found.get('volume'), found.get('price_per_unit'), found.get('total_cost')) == (11.482, 2.899, 33.29)


# -- the Quick Fuel endpoint -------------------------------------------------------------

def _photo():
    return (io.BytesIO(b'\xff\xd8fake'), 'p.jpg')


def test_scan_pump(auth_client, sample_vehicle, monkeypatch):
    monkeypatch.setattr(pr, 'read_pump', lambda data, expected_price=None: {
        'volume': 11.482, 'price_per_unit': 2.899, 'total_cost': 33.29, 'consistent': True})
    resp = auth_client.post('/fuel/quick/scan', data={'kind': 'pump', 'vehicle_id': sample_vehicle.id,
                                                      'photo': _photo()}, content_type='multipart/form-data')
    assert resp.get_json() == {'volume': 11.482, 'price_per_unit': 2.899, 'total_cost': 33.29,
                               'confidence': 'high'}


def test_scan_odometer_converts_units(auth_client, sample_vehicle, monkeypatch):
    # sample_vehicle is kept in km; the dashboard shows miles
    monkeypatch.setattr(pr, 'read_odometer', lambda data, last_odometer=None: {'odometer': 50.0, 'unit': 'mi'})
    data = auth_client.post('/fuel/quick/scan', data={'kind': 'odometer', 'vehicle_id': sample_vehicle.id,
                                                      'photo': _photo()},
                            content_type='multipart/form-data').get_json()
    assert data['odometer'] == 80 and data['converted_from'] == 'mi'


def test_scan_nothing_found(auth_client, sample_vehicle, monkeypatch):
    monkeypatch.setattr(pr, 'read_odometer', lambda data, last_odometer=None: {})
    resp = auth_client.post('/fuel/quick/scan', data={'kind': 'odometer', 'photo': _photo()},
                            content_type='multipart/form-data')
    assert resp.status_code == 422 and 'odometer' in resp.get_json()['error']


def test_scan_unknown_kind(auth_client):
    resp = auth_client.post('/fuel/quick/scan', data={'kind': 'selfie', 'photo': _photo()},
                            content_type='multipart/form-data')
    assert resp.status_code == 400


def test_quick_page_has_three_photo_buttons(auth_client, sample_vehicle, monkeypatch):
    from app.services import receipt_ocr
    monkeypatch.setattr(receipt_ocr, 'tesseract_available', lambda: True)
    html = auth_client.get('/fuel/quick').get_data(as_text=True)
    for attr in ('data-scan-odometer', 'data-scan-pump', 'data-scan-receipt'):
        assert attr in html


def test_photos_are_attached_to_the_fill_up(auth_client, sample_vehicle):
    from app.models import FuelLog
    auth_client.post('/fuel/quick', data={
        'vehicle_id': str(sample_vehicle.id), 'odometer': '1500', 'volume': '30', 'price_per_unit': '1.6',
        'is_full_tank': 'on', 'pump_photo': (io.BytesIO(b'\x89PNG a'), 'pump.png'),
        'odometer_photo': (io.BytesIO(b'\x89PNG b'), 'odo.png')}, content_type='multipart/form-data')
    log = FuelLog.query.filter_by(vehicle_id=sample_vehicle.id).one()
    assert sorted(a.description for a in log.attachments) == ['Odometer', 'Pump display']
