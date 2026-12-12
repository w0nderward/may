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


# -- wider shots: the display is only part of the photo -----------------------------

def _segments(draw, text, x, y, w, h, t, gap, fg):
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


def _wide_pump(values, lcd=True):
    """A phone photo of a pump: a grey pump face with a lit-up bar, grade
    buttons and a sticker, and the display (dark digits on a pale LCD, or lit
    digits on black) taking up only part of it, with light falling off to one side."""
    from PIL import Image, ImageDraw
    img = Image.new('RGB', (3000, 4000), (150, 155, 160))
    draw = ImageDraw.Draw(img)
    draw.rectangle((300, 200, 2700, 520), fill=(200, 30, 30))            # brand bar
    draw.rectangle((350, 260, 2650, 460), fill=(240, 240, 240))
    bg, fg = ((170, 185, 160), (25, 30, 25)) if lcd else ((10, 10, 10), (255, 90, 40))
    draw.rectangle((700, 900, 2300, 2100), fill=(60, 60, 60))           # bezel
    draw.rectangle((760, 960, 2240, 2040), fill=bg)
    for row, text in enumerate(values):
        _segments(draw, text, 1150, 1020 + row * 340, 120, 230, 26, 40, fg)
    for i in range(3):                                                  # grade buttons
        x = 500 + i * 750
        draw.rectangle((x, 2600, x + 600, 3100), fill=(40, 40, 120))
        _segments(draw, ('87', '89', '93')[i], x + 200, 2700, 60, 110, 13, 22, (255, 255, 255))
    draw.rectangle((1100, 3300, 1900, 3700), fill=(250, 220, 0))       # sticker
    for y in range(3350, 3650, 60):
        draw.rectangle((1150, y, 1850, y + 20), fill=(20, 20, 20))
    shade = Image.linear_gradient('L').rotate(90).resize(img.size)     # uneven light
    img = Image.composite(img, Image.new('RGB', img.size, (0, 0, 0)), shade.point(lambda p: 120 + p // 2))
    out = io.BytesIO()
    img.save(out, format='JPEG', quality=88)
    return out.getvalue()


def _wide_dashboard(odometer):
    """A dashboard photo: dark cluster, two dial faces, a clock, and the
    odometer in lit digits between the dials."""
    from PIL import Image, ImageDraw
    img = Image.new('RGB', (4000, 3000), (35, 35, 40))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 2400, 4000, 3000), fill=(90, 80, 70))           # steering column
    for cx in (900, 3100):
        draw.ellipse((cx - 650, 500, cx + 650, 1800), outline=(230, 230, 230), width=30)
        draw.line((cx, 1150, cx - 400, 800), fill=(255, 60, 30), width=40)
    _segments(draw, '10', 1650, 500, 70, 130, 16, 26, (200, 200, 200))  # clock
    _segments(draw, '42', 1900, 500, 70, 130, 16, 26, (200, 200, 200))
    draw.rectangle((1500, 1100, 2500, 1500), fill=(5, 5, 5))
    _segments(draw, odometer, 1600, 1200, 90, 170, 20, 30, (240, 240, 240))
    out = io.BytesIO()
    img.save(out, format='JPEG', quality=88)
    return out.getvalue()


def _gray(data):
    return pr._resize(pr._load(data))


def test_display_lines_found_in_a_wide_pump_photo():
    gray = _gray(_wide_pump(['33.29', '11.482', '2.899']))
    lines = pr.display_lines(gray)
    # The display's three rows are found, biggest characters on the photo,
    # each as its own line, top to bottom. Display spans x 760..2240 and
    # y 960..2040 of a 3000x4000 photo, i.e. 0.25..0.75 and 0.24..0.51.
    w, h = gray.size
    display = [l for l in lines if 0.24 * w < l[0] < 0.5 * w and 0.24 * h < l[1] < 0.51 * h]
    assert len(display) == 3
    assert [l[1] for l in display] == sorted(l[1] for l in display)
    heights = [l[4] for l in display]
    assert max(heights) < 1.2 * min(heights)


def test_display_lines_found_on_a_lit_display():
    gray = _gray(_wide_pump(['33.29', '11.482', '2.899'], lcd=False))
    w, h = gray.size
    display = [l for l in pr.display_lines(gray) if 0.24 * w < l[0] < 0.5 * w and 0.24 * h < l[1] < 0.51 * h]
    assert len(display) == 3


def test_display_lines_found_on_a_dashboard():
    gray = _gray(_wide_dashboard('87654'))
    w, h = gray.size
    odo = [l for l in pr.display_lines(gray) if 0.37 * w < l[0] < 0.5 * w and 0.37 * h < l[1] < 0.5 * h]
    assert len(odo) == 1


def test_display_lines_on_a_blank_photo():
    from PIL import Image
    assert pr.display_lines(Image.new('L', (1200, 900), 128)) == []


needs_ocr = pytest.mark.skipif(shutil.which('tesseract') is None or not pr.ssd_available(),
                               reason='Tesseract or the seven-segment model is not installed')


@needs_ocr
@pytest.mark.parametrize('lcd', [True, False])
def test_reads_a_wide_pump_photo(lcd):
    found = pr.read_pump(_wide_pump(['33.29', '11.482', '2.899'], lcd=lcd))
    assert (found.get('volume'), found.get('price_per_unit'), found.get('total_cost')) == (11.482, 2.899, 33.29)


@needs_ocr
def test_reads_a_wide_dashboard_photo():
    assert pr.read_odometer(_wide_dashboard('87654'), last_odometer=87300)['odometer'] == 87654.0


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
