"""Read the odometer and the pump display from photos, entirely on this server.

Uses Tesseract (already in the image for receipts) plus a Tesseract model
trained on seven-segment digits, the kind on most pump displays and many
dashboards (tessdata_ssd, Apache-2.0, downloaded into the image at build
time). Nothing is sent anywhere.

Photos of screens are hard for OCR, so this reads each photo several ways
(as-is, high-contrast, inverted for lit digits on a dark background, with and
without the seven-segment model) and then uses what May already knows to
pick the answer:

* pump: gallons x price must come to the total; that also puts back decimal
  points the camera did not catch ("11482" -> 11.482);
* odometer: the reading next to "ODO" wins; otherwise the number just above
  the vehicle's last known odometer, which rules out trip meters, clocks and
  temperatures.
"""
import io
import itertools
import os
import re
import subprocess

from app.services.receipt_ocr import (MAX_IMAGE_BYTES, ReceiptScanError, parse_receipt,
                                      tesseract_available)

SSD_DIR = os.environ.get('MAY_SSD_TESSDATA', '/opt/tessdata-ssd')
SSD_LANG = 'ssd'
OCR_TIMEOUT = 25

VOLUME_RANGE = (0.5, 400)
PRICE_RANGE = (0.3, 15)
TOTAL_RANGE = (1, 2500)
ODOMETER_MAX = 3_000_000
ODO_AHEAD = 6000            # a new reading is rarely this far past the last one


def ssd_available():
    return os.path.isfile(os.path.join(SSD_DIR, f'{SSD_LANG}.traineddata'))


# -- image preparation -------------------------------------------------------------

def _load(data):
    from PIL import Image, ImageOps, UnidentifiedImageError
    if not data:
        raise ReceiptScanError('No photo was received.')
    if len(data) > MAX_IMAGE_BYTES:
        raise ReceiptScanError('That photo is too large (15 MB max).')
    try:
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img)
    except (UnidentifiedImageError, OSError) as e:
        raise ReceiptScanError('That file is not an image May can read.') from e
    return img.convert('L')


def _resize(img, longest=1800):
    scale = longest / max(img.size)
    if 0.9 < scale < 1.1:
        return img
    return img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))))


def _threshold(img):
    """Black digits on white, whatever the display's colours."""
    from PIL import ImageOps
    hist = img.histogram()
    total = sum(hist)
    # Otsu's threshold
    sum_all = sum(i * h for i, h in enumerate(hist))
    w_b = sum_b = 0
    best, level = 0, 128
    for i, h in enumerate(hist):
        w_b += h
        if w_b == 0:
            continue
        w_f = total - w_b
        if w_f == 0:
            break
        sum_b += i * h
        m_b, m_f = sum_b / w_b, (sum_all - sum_b) / w_f
        between = w_b * w_f * (m_b - m_f) ** 2
        if between > best:
            best, level = between, i
    bw = img.point(lambda p: 255 if p > level else 0)
    # Digits are the minority: if most pixels are dark, the digits are light.
    dark = sum(bw.histogram()[:128])
    if dark > total / 2:
        bw = ImageOps.invert(bw)
    return bw


def variants(img):
    """Differently prepared copies of the photo for OCR."""
    from PIL import ImageFilter, ImageOps
    base = ImageOps.autocontrast(_resize(img), cutoff=2)
    bw = _threshold(base)
    # Seven-segment digits have gaps between segments; thickening closes them.
    thick = bw.filter(ImageFilter.MinFilter(5))
    return [base, bw, thick]


def _png(img):
    out = io.BytesIO()
    img.save(out, format='PNG')
    return out.getvalue()


def _tesseract(png, lang='eng', psm=6, whitelist=None, ssd=False):
    cmd = ['tesseract', 'stdin', 'stdout', '--psm', str(psm), '-l', lang]
    if ssd:
        cmd[1:1] = ['--tessdata-dir', SSD_DIR]
    if whitelist:
        cmd += ['-c', f'tessedit_char_whitelist={whitelist}']
    try:
        proc = subprocess.run(cmd, input=png, capture_output=True, timeout=OCR_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        return ''
    return proc.stdout.decode('utf-8', 'replace') if proc.returncode == 0 else ''


def read_texts(data, digits_only=False):
    """OCR text from every variant/model combination, for the parsers below."""
    if not tesseract_available():
        raise ReceiptScanError('Photo reading is not installed on this server.')
    img = _load(data)
    texts = []
    whitelist = '0123456789.,' if digits_only else None
    for i, variant in enumerate(variants(img)):
        png = _png(variant)
        if i < 2:   # labels such as ODO, GALLONS and SALE need the normal model
            texts.append(_tesseract(png, 'eng', 6))
        texts.append(_tesseract(png, 'eng', 11, whitelist='0123456789.,'))
        if ssd_available():
            texts.append(_tesseract(png, SSD_LANG, 6, whitelist='0123456789.', ssd=True))
            texts.append(_tesseract(png, SSD_LANG, 11, whitelist='0123456789.', ssd=True))
    return [t for t in texts if t and t.strip()]


# -- splitting a display into rows of big digits -----------------------------------

def _ink(img):
    """2-D list of booleans: True where the thresholded image is dark."""
    w, h = img.size
    data = img.load()
    return [[data[x, y] < 128 for x in range(w)] for y in range(h)], w, h


def digit_rows(bw, min_height_frac=0.06):
    """Crops of each band of large characters, top to bottom, with small text
    such as labels trimmed away. ``bw`` is black-on-white."""
    from PIL import ImageFilter
    small = bw.filter(ImageFilter.MedianFilter(5))         # drop speckle and dust
    small.thumbnail((700, 700))
    small = small.filter(ImageFilter.MedianFilter(3))
    merged = small.filter(ImageFilter.MinFilter(3))       # join segment gaps
    ink, w, h = _ink(merged)
    row_ink = [sum(r) for r in ink]
    threshold = max(2, max(row_ink or [0]) * 0.08)
    bands, start = [], None
    for y, count in enumerate(row_ink + [0]):
        if count > threshold and start is None:
            start = y
        elif count <= threshold and start is not None:
            if y - start >= h * min_height_frac:
                bands.append((start, y))
            start = None
    crops = []
    sx, sy = bw.width / w, bw.height / h
    for top, bottom in bands:
        height = bottom - top
        # Columns whose ink spans most of the band belong to big digits.
        tall = []
        for x in range(w):
            ys = [y for y in range(top, bottom) if ink[y][x]]
            tall.append(bool(ys) and (ys[-1] - ys[0]) >= 0.6 * height)
        cols = [x for x, t in enumerate(tall) if t]
        if not cols:
            continue
        left, right = cols[0], cols[-1]
        pad = int(height * 0.25)
        box = (max(0, int((left - pad) * sx)), max(0, int((top - pad // 2) * sy)),
               min(bw.width, int((right + pad) * sx)), min(bw.height, int((bottom + pad // 2) * sy)))
        if box[2] - box[0] > 10 and box[3] - box[1] > 10:
            crops.append(bw.crop(box))
    return crops


def row_numbers(data):
    """For each row of big digits: every reading OCR produced for it."""
    from PIL import ImageFilter, ImageOps
    img = _load(data)
    base = ImageOps.autocontrast(_resize(img), cutoff=2)
    bw = _threshold(base).filter(ImageFilter.MedianFilter(3))
    rows = []
    for crop in digit_rows(bw):
        crop = ImageOps.expand(crop, border=20, fill=255)
        tokens = []
        for prepared in (crop, crop.filter(ImageFilter.MinFilter(3))):
            png = _png(prepared)
            texts = [_tesseract(png, 'eng', 7, whitelist='0123456789.,')]
            if ssd_available():
                texts.append(_tesseract(png, SSD_LANG, 7, whitelist='0123456789.', ssd=True))
            for text in texts:
                for token in _numbers(text.replace(' ', '')):
                    if token not in tokens:
                        tokens.append(token)
        if tokens:
            rows.append(tokens)
    return rows


# -- finding the display in a wider photo ------------------------------------------
#
# A photo taken at the pump or in the car shows much more than the display: the
# pump's body, grade buttons, stickers, the steering wheel. Thresholding the whole
# photo at one level then loses the digits, and splitting it into full-width
# bands mixes them with everything beside them. So first look for lines of large,
# similar-sized characters anywhere in the photo, each judged against its own
# surroundings, and read each line on its own.

FIND_SIZE = 720           # longest side of the copy the search runs on
MAX_LINES = 10            # candidate lines read with OCR, largest first


def _local_ink(gray, dark=True, offset=14):
    """Black-on-white map of what is darker (``dark``) or lighter than its
    neighbourhood, so a dim display and a bright sticker don't need one level."""
    from PIL import ImageChops, ImageFilter
    radius = max(4, max(gray.size) // 18)
    local = gray.filter(ImageFilter.BoxBlur(radius))
    diff = ImageChops.subtract(local, gray) if dark else ImageChops.subtract(gray, local)
    return diff.point(lambda p: 0 if p > offset else 255)


def _components(bw):
    """Bounding boxes and ink counts of the connected dark areas of ``bw``."""
    w, h = bw.size
    ink = bytearray(1 if p < 128 else 0 for p in bw.tobytes())
    seen = bytearray(w * h)
    boxes = []
    for start in range(w * h):
        if not ink[start] or seen[start]:
            continue
        seen[start] = 1
        stack = [start]
        x0 = x1 = start % w
        y0 = y1 = start // w
        count = 0
        while stack:
            i = stack.pop()
            count += 1
            x, y = i % w, i // w
            if x < x0:
                x0 = x
            elif x > x1:
                x1 = x
            if y < y0:
                y0 = y
            elif y > y1:
                y1 = y
            for j in ((i - 1) if x > 0 else -1, (i + 1) if x < w - 1 else -1,
                      i - w, i + w):
                if 0 <= j < w * h and ink[j] and not seen[j]:
                    seen[j] = 1
                    stack.append(j)
        boxes.append((x0, y0, x1 + 1, y1 + 1, count))
    return boxes


def _char_boxes(bw, plain=None):
    """Components of ``bw`` shaped like a large character, or a few run
    together. How solid each one is comes from ``plain``, the map before its
    gaps were closed, so a small 8 doesn't pass for a solid block."""
    w, h = bw.size
    plain = plain or bw
    out = []
    for x0, y0, x1, y1, count in _components(bw):
        bw_, bh = x1 - x0, y1 - y0
        if plain is not bw and 0.025 * h <= bh:
            count = sum(plain.crop((x0, y0, x1, y1)).histogram()[:128])
        if not (0.025 * h <= bh <= 0.45 * h) or bw_ < 2:
            continue
        if bh / bw_ > 15:                       # a thin line, not a character
            continue
        if bw_ > 12 * bh:                       # an edge or a long bar
            continue
        fill = count / (bw_ * bh)
        if fill < 0.08:                         # outlines
            continue
        if fill > 0.9 and bh < 3 * bw_:         # solid blocks (a seven-segment 1 is a solid bar)
            continue
        out.append((x0, y0, x1, y1))
    return out


def _group_lines(boxes):
    """Join character boxes of similar height that sit side by side into lines."""
    parent = list(range(len(boxes)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    order = sorted(range(len(boxes)), key=lambda i: boxes[i][0])
    for a_pos, a in enumerate(order):
        ax0, ay0, ax1, ay1 = boxes[a]
        ah = ay1 - ay0
        for b in order[a_pos + 1:]:
            bx0, by0, bx1, by1 = boxes[b]
            bh = by1 - by0
            tall = max(ah, bh)
            if bx0 - ax1 > 1.2 * tall:
                continue
            if not 0.6 <= ah / bh <= 1.65:
                continue
            if abs((ay0 + ay1) - (by0 + by1)) / 2 > 0.35 * tall:
                continue
            parent[find(a)] = find(b)
    groups = {}
    for i in range(len(boxes)):
        groups.setdefault(find(i), []).append(boxes[i])
    lines = []
    for members in groups.values():
        x0 = min(b[0] for b in members)
        y0 = min(b[1] for b in members)
        x1 = max(b[2] for b in members)
        y1 = max(b[3] for b in members)
        height = sorted(b[3] - b[1] for b in members)[len(members) // 2]
        # Three digits or more: wide enough for them, as separate characters
        # or run together.
        if x1 - x0 >= 1.3 * height:
            lines.append((x0, y0, x1, y1, height, len(members)))
    return lines


def _area(box):
    return (box[2] - box[0]) * (box[3] - box[1])


def _overlap(a, b):
    """How much of the smaller box lies inside the other, 0 to 1."""
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    smaller = min(_area(a), _area(b))
    return ix * iy / smaller if smaller else 0


def _join_vertical(bw, reach):
    """Grow ink up and down by ``reach`` pixels, closing the gap between the
    upper and lower segments of a seven-segment digit without joining rows."""
    from PIL import Image, ImageChops
    w, h = bw.size
    out = bw
    for k in range(1, reach + 1):
        up = Image.new('L', (w, h), 255)
        up.paste(bw.crop((0, k, w, h)), (0, 0))
        down = Image.new('L', (w, h), 255)
        down.paste(bw.crop((0, 0, w, h - k)), (0, k))
        out = ImageChops.darker(out, ImageChops.darker(up, down))
    return out


def display_lines(gray):
    """Boxes (in ``gray``'s pixels) around lines of large characters, top to
    bottom, whether the digits are dark on a light screen or lit on a dark one."""
    from PIL import ImageFilter
    small = gray.copy()
    small.thumbnail((FIND_SIZE, FIND_SIZE))
    scale = gray.width / small.width
    found = []
    for dark in (True, False):
        bw = _local_ink(small, dark=dark)
        bw = bw.filter(ImageFilter.MedianFilter(3))       # speckle
        bw = bw.filter(ImageFilter.MinFilter(3))          # join seven-segment gaps
        joined = _join_vertical(bw, 3)                    # a 1 is two segments one above the other
        found += _group_lines(_char_boxes(joined, plain=bw))
    # A frame around the display, or a dial with the odometer inside it, can
    # pass for one or two big characters. One that holds a line of much smaller
    # characters is a container, not text: drop it so the line inside is read.
    # (A real row of digits is three or more characters; the holes inside its
    # 8s and 9s can make a smaller line inside it, which must not count.)
    found = [line for line in found
             if line[5] > 2 or not any(other[4] < 0.75 * line[4] and _overlap(line, other) > 0.8
                                       and _area(other) < _area(line) for other in found)]
    # Lines of several characters before single blobs, then largest first.
    found.sort(key=lambda line: (line[5] > 1, line[4]), reverse=True)
    kept = []
    for line in found:
        if all(_overlap(line, other) < 0.5 for other in kept):
            kept.append(line)
        if len(kept) == MAX_LINES:
            break
    kept.sort(key=lambda line: line[1])
    return [tuple(int(v * scale) for v in line[:5]) for line in kept]


def _line_crop(gray, line, target_height=64):
    """One line, black on white, scaled to a size Tesseract reads well."""
    from PIL import ImageOps
    x0, y0, x1, y1, height = line
    pad_x, pad_y = int(height * 0.35), int(height * 0.25)
    crop = gray.crop((max(0, x0 - pad_x), max(0, y0 - pad_y),
                      min(gray.width, x1 + pad_x), min(gray.height, y1 + pad_y)))
    scale = target_height / max(1, height)
    crop = crop.resize((max(1, int(crop.width * scale)), max(1, int(crop.height * scale))))
    crop = _threshold(ImageOps.autocontrast(crop, cutoff=2))
    return ImageOps.expand(crop, border=20, fill=255)


def display_readings(data):
    """For each line of large characters found anywhere in the photo, the raw
    OCR texts read from it. Lines are top to bottom."""
    from PIL import ImageFilter
    gray = _resize(_load(data))
    readings = []
    for line in display_lines(gray):
        crop = _line_crop(gray, line)
        texts = []
        for prepared in (crop, crop.filter(ImageFilter.MinFilter(3))):
            png = _png(prepared)
            # The colon lets a clock be recognised and skipped on the dashboard.
            texts.append(_tesseract(png, 'eng', 7, whitelist='0123456789.,:'))
            if ssd_available():
                texts.append(_tesseract(png, SSD_LANG, 7, whitelist='0123456789.', ssd=True))
        texts = [t for t in texts if t and t.strip()]
        if texts:
            readings.append(texts)
    return readings


def _row_tokens(texts):
    """Every number read from one line, repeats kept: how many passes agree on
    a reading helps choose between readings that each add up."""
    return [token for text in texts for token in _numbers(text.replace(' ', ''))]


# -- the pump ----------------------------------------------------------------------

def _numbers(text):
    """Every number in the text, with the decimals as printed."""
    out = []
    for m in re.finditer(r'\d+(?:[.,]\d+)?', text):
        token = m.group(0).replace(',', '.')
        if token.count('.') <= 1:
            out.append(token)
    return out


def _readings(token):
    """A number as read, plus the readings with a decimal point the camera
    may have missed (seven-segment points are tiny)."""
    values = set()
    try:
        values.add(float(token))
    except ValueError:
        return values
    if '.' not in token and 3 <= len(token) <= 6:
        n = int(token)
        for places in (1, 2, 3):
            values.add(n / 10 ** places)
    return values


def pump_from_texts(texts, expected_price=None):
    """{'volume', 'price_per_unit', 'total_cost'} from pump OCR, or what was found."""
    # Labelled lines first (GALLONS 11.482, PRICE/GAL 2.899, SALE $33.29).
    labelled = {}
    for text in texts:
        result = parse_receipt(text.replace('SALE', 'TOTAL').replace('Sale', 'TOTAL'))
        if result.get('confidence') == 'high':
            return {k: result[k] for k in ('volume', 'price_per_unit', 'total_cost')} | {'consistent': True}
        for k in ('volume', 'price_per_unit', 'total_cost'):
            labelled.setdefault(k, result.get(k))

    # Unlabelled numbers: only trust three that are each at least 3 digits
    # long and agree with each other.
    tokens = []
    for text in texts:
        for token in _numbers(text):
            if len(re.sub(r'\D', '', token)) >= 3 and token not in tokens:
                tokens.append(token)
    found = pump_from_rows([[t] for t in tokens], expected_price=expected_price)
    if found:
        return found

    found = {k: v for k, v in labelled.items() if v}
    return found


def _digits(value, decimals):
    return f'{value:.{decimals}f}'.replace('.', '')


def _near_miss(value, decimals, tokens):
    """Does a row show ``value`` with at most one digit misread? Allows the
    last digit to be off by a little, since pumps round. Returns the value the
    row most likely shows (worked out from it, not rounded from ``value``), or
    False."""
    step = 10 ** -decimals
    for k in (0, -1, 1, -2, 2):                 # nearest to the worked-out value first
        candidate = round(value + k * step, decimals)
        w = _digits(candidate, decimals)
        for token in tokens:
            got = re.sub(r'\D', '', token)
            if len(got) == len(w) and sum(a != b for a, b in zip(got, w)) <= 1:
                return candidate
    return False


def _role_readings(tokens, role):
    """Plausible values of a row's tokens for one role. Pumps show volume and
    price with 3 decimals and the sale with 2, so a token whose point was
    missed ("11482") is read that way."""
    decimals = 2 if role == 'total' else 3
    rng = {'volume': VOLUME_RANGE, 'price': PRICE_RANGE, 'total': TOTAL_RANGE}[role]
    out = set()
    for token in tokens:
        digits = re.sub(r'\D', '', token)
        if len(digits) < 3:
            continue
        if '.' in token:
            try:
                value = float(token)
            except ValueError:
                continue
        else:
            if len(digits) < 4:
                continue
            value = int(digits) / 10 ** decimals
        if rng[0] <= value <= rng[1]:
            out.add(round(value, decimals))
    return out


def _doubt(tokens, role, value):
    """0 when every pass read ``value`` on this row, up to 0.02 when few did.
    Small enough to only choose between clean matches."""
    readings = [_role_readings([token], role) for token in tokens]
    readings = [r for r in readings if r]          # fragments don't count either way
    if not readings:
        return 0.02
    return 0.02 * (1 - sum(value in r for r in readings) / len(readings))


# Typical US pump layout: sale on top, then gallons, then price.
_USUAL_ORDER = ('total', 'volume', 'price')


def pump_from_rows(rows, expected_price=None):
    """Volume, price and total from three different rows of the display.

    A clean match (volume x price = total) wins; otherwise two clean rows and
    a third that shows the worked-out value with one digit misread."""
    best, best_score = None, None

    def consider(v, p, t, score, order):
        nonlocal best, best_score
        if expected_price:
            score += 0.5 * min(1, abs(p - expected_price) / expected_price)
        elif not 1.5 <= p <= 7:
            score += 0.3                     # unusual US price per gallon
        if order != _USUAL_ORDER:
            score += 0.1
        if best_score is None or score < best_score:
            best, best_score = (v, p, t), score

    n = len(rows)
    for iv, ip, it in itertools.permutations(range(n), 3):
        order = tuple(r for _, r in sorted([(iv, 'volume'), (ip, 'price'), (it, 'total')]))
        vs = _role_readings(rows[iv], 'volume')
        ps = _role_readings(rows[ip], 'price')
        ts = _role_readings(rows[it], 'total')
        for v in vs:
            for p in ps:
                product = v * p
                for t in ts:
                    if abs(product - t) <= 0.015:
                        doubt = (_doubt(rows[iv], 'volume', v) + _doubt(rows[ip], 'price', p)
                                 + _doubt(rows[it], 'total', t))
                        consider(v, p, t, abs(product - t) / t + doubt, order)
                shown = TOTAL_RANGE[0] <= product <= TOTAL_RANGE[1] and _near_miss(product, 2, rows[it])
                if shown:
                    consider(v, p, shown, 0.4, order)
            for t in ts:
                price = t / v
                shown = PRICE_RANGE[0] <= price <= PRICE_RANGE[1] and _near_miss(price, 3, rows[ip])
                if shown:
                    consider(v, shown, t, 0.4, order)
        for p in ps:
            for t in ts:
                volume = t / p
                shown = VOLUME_RANGE[0] <= volume <= VOLUME_RANGE[1] and _near_miss(volume, 3, rows[iv])
                if shown:
                    consider(shown, p, t, 0.4, order)
    if best:
        v, p, t = best
        return {'volume': v, 'price_per_unit': p, 'total_cost': t, 'consistent': best_score < 0.35}

    # Only two rows read: the larger figure is the volume, the other the price.
    if n == 2:
        pairs = []
        for a, b in itertools.permutations(range(2), 2):
            for v in _role_readings(rows[a], 'volume'):
                for p in _role_readings(rows[b], 'price'):
                    if v >= p and TOTAL_RANGE[0] <= v * p <= TOTAL_RANGE[1]:
                        pairs.append((abs(p - expected_price) if expected_price else abs(p - 3.5), v, p))
        if pairs:
            _, v, p = min(pairs)
            return {'volume': v, 'price_per_unit': p, 'total_cost': round(v * p, 2), 'consistent': False}
    return {}


def read_pump(data, expected_price=None):
    """The display's lines found anywhere in the photo first, then full-width
    rows, then the whole photo. The first answer whose figures agree wins;
    otherwise the first answer found, flagged as a guess."""
    if not tesseract_available():
        raise ReceiptScanError('Photo reading is not installed on this server.')
    guess = {}
    for rows in (lambda: [_row_tokens(texts) for texts in display_readings(data)],
                 lambda: row_numbers(data)):
        found = pump_from_rows([row for row in rows() if row], expected_price=expected_price)
        if found.get('consistent'):
            return _complete_pump(found)
        guess = guess or found
    if guess:
        # Reading the whole photo again is slow and rarely beats a row answer.
        return _complete_pump(guess)
    return _complete_pump(pump_from_texts(read_texts(data), expected_price=expected_price))


def _complete_pump(found):
    """Work out the third figure when only two were read."""
    if not found:
        return {}
    v, p, t = found.get('volume'), found.get('price_per_unit'), found.get('total_cost')
    if v and p and not t:
        found['total_cost'] = round(v * p, 2)
    elif v and t and not p:
        found['price_per_unit'] = round(t / v, 3)
    elif p and t and not v:
        found['volume'] = round(t / p, 3)
    return found


# -- the odometer ------------------------------------------------------------------

# "ODO", as OCR tends to see it ("0D0", "OPO", "opo"...)
_ODO_LABEL = re.compile(r'(?<![A-Z0-9])[O0][DP][O0](?![A-Z])', re.I)
_GROUPED = re.compile(r'(?<!\d)\d{1,3}(?:,\s?\d{3})+(?!\d)|(?<!\d)\d{2,3}[. ]\d{3}(?![\d.])')
# A number glued to a letter ("A7654") is usually a misread digit: skip it.
_PLAIN = re.compile(r'(?<![\d.A-Z])\d{4,7}(?![\d.]*\d)')


def odometer_from_texts(texts, last_odometer=None):
    """The odometer reading (and unit, if shown), by vote across OCR passes."""
    from collections import Counter
    votes = Counter()
    unit = None
    for text in texts:
        upper = text.upper()
        if unit is None:
            if re.search(r'\d\s*KM\b|\bKM\b', upper):
                unit = 'km'
            elif re.search(r'\d\s*MI(LES)?\b|\bMI(LES)?\b', upper):
                unit = 'mi'
        for line in upper.splitlines():
            labelled = bool(_ODO_LABEL.search(line))
            if not labelled and re.search(r'\d\s*:\s*\d\d|°|TRIP', line):
                continue   # clocks, temperatures, trip meters
            seen = set()
            for m in list(_GROUPED.finditer(line)) + list(_PLAIN.finditer(line)):
                value = int(re.sub(r'\D', '', m.group(0)))
                if 100 <= value <= ODOMETER_MAX and value not in seen:
                    seen.add(value)
                    votes[value] += 2 if labelled else 1
    if not votes:
        return {}
    if last_odometer:
        ahead = {v: n for v, n in votes.items() if last_odometer <= v <= last_odometer + ODO_AHEAD}
        if not ahead:
            return {}
        value = max(ahead, key=lambda v: (ahead[v], -(v - last_odometer)))
    else:
        top = max(votes.values())
        if top < 2:
            return {}          # nothing read twice: too unsure to offer
        value = max(v for v, n in votes.items() if n == top)
    out = {'odometer': float(value)}
    if unit:
        out['unit'] = unit
    return out


def read_odometer(data, last_odometer=None):
    """Lines of large digits found anywhere in the photo first; the whole photo
    (which also finds the ODO label and the unit) only when they don't settle it."""
    if not tesseract_available():
        raise ReceiptScanError('Photo reading is not installed on this server.')
    texts = [text for line in display_readings(data) for text in line]
    found = odometer_from_texts(texts, last_odometer=last_odometer)
    if found:
        return found
    return odometer_from_texts(texts + read_texts(data), last_odometer=last_odometer)
