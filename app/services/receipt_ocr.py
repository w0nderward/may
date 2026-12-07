"""Read a fuel receipt photo and pull out volume, price per unit and total.

OCR runs locally through the ``tesseract`` binary (installed in the Docker
image), so receipt photos never leave the server. The parser is deliberately
forgiving: pump receipts vary wildly, so it collects every plausible number
near a keyword and then keeps the combination that agrees with itself
(volume x price ~= total).
"""
import io
import re
import shutil
import subprocess

MAX_IMAGE_BYTES = 15 * 1024 * 1024

VOLUME_RANGE = (0.5, 400)     # gallons or litres
PRICE_RANGE = (0.3, 15)       # per gallon or litre
TOTAL_RANGE = (1, 2500)

_NUM = r'(\d{1,4}[.,]\d{2,3})'
_VOL_UNITS = r'(?:GALLONS?|GALS?|GL|G|LITRES?|LITERS?|LTRS?|L)'
_VOL_WORDS = r'(?:GALLONS?|GALS?|VOLUME|VOL|QTY|QUANTITY|LITRES?|LITERS?|LTRS?)'
_PRICE_WORDS = (r'(?:PRICE\s*/\s*GAL(?:LON)?|PRICE\s*/\s*G|PRICE\s*/\s*L(?:ITRE|ITER)?|\$\s*/\s*GAL|\$\s*/\s*G|'
                r'PPG|PPL|UNIT\s*PRICE|PER\s*GAL(?:LON)?|PRICE|/GAL|/G|/L)')
_TOTAL_WORDS = r'(?:TOTAL|SALE|AMOUNT|AMT|FUEL\s*SALE|PURCHASE|BALANCE\s*DUE|CHARGED?)'


class ReceiptScanError(Exception):
    """A message that is safe to show to the user."""


def _num(text):
    try:
        return float(text.replace(',', '.'))
    except (TypeError, ValueError):
        return None


def _within(value, bounds):
    return value is not None and bounds[0] <= value <= bounds[1]


_NUMBERISH = re.compile(r'(?<![A-Z0-9])[0-9OSIL]{1,4}[.,][0-9OSIL]{1,2}[0-9O](?![0-9])')
_OCR_DIGITS = str.maketrans({'O': '0', 'S': '5', 'I': '1', 'L': '1'})


def _clean(text):
    """Uppercase, and undo common OCR letter-for-digit swaps inside numbers
    ("1O.5OO" -> "10.500"). Only number-shaped tokens with a real digit are touched."""
    text = text.upper()

    def fix(m):
        token = m.group(0)
        return token.translate(_OCR_DIGITS) if any(c.isdigit() for c in token) else token
    return _NUMBERISH.sub(fix, text)


def parse_receipt(text):
    """Best guess at {'volume', 'price_per_unit', 'total_cost'} from OCR text.

    Keys are only present when found. Also returns 'confidence': 'high' when
    the three figures agree with each other, otherwise 'low'.
    """
    volumes, prices, totals = [], [], []
    for raw_line in _clean(text or '').splitlines():
        line = raw_line.strip()
        if not line:
            continue
        is_subtotal = 'SUBTOTAL' in line or 'SUB TOTAL' in line or 'TAX' in line

        for m in re.finditer(_NUM + r'\s*' + _VOL_UNITS + r'\b', line):
            volumes.append(_num(m.group(1)))
        for m in re.finditer(_VOL_WORDS + r'\W{0,4}' + _NUM, line):
            volumes.append(_num(m.group(1)))

        for m in re.finditer(_PRICE_WORDS + r'\W{0,4}\$?\s*' + _NUM, line):
            prices.append(_num(m.group(1)))
        for m in re.finditer(r'@\s*\$?\s*' + _NUM, line):
            prices.append(_num(m.group(1)))
        for m in re.finditer(r'\$?\s*' + _NUM + r'\s*/\s*(?:GAL|G|L)\b', line):
            prices.append(_num(m.group(1)))

        if not is_subtotal and re.search(_TOTAL_WORDS, line):
            for m in re.finditer(r'\$?\s*(\d{1,4}[.,]\d{2})(?!\d)', line):
                totals.append(_num(m.group(1)))

    volumes = [v for v in volumes if _within(v, VOLUME_RANGE)]
    prices = [p for p in prices if _within(p, PRICE_RANGE)]
    totals = [t for t in totals if _within(t, TOTAL_RANGE)]

    # Prefer a combination that agrees with itself.
    for v in volumes:
        for p in prices:
            for t in totals:
                if abs(v * p - t) <= max(0.05, t * 0.02):
                    return {'volume': v, 'price_per_unit': p, 'total_cost': t, 'confidence': 'high'}
    for v in volumes:
        for t in totals:
            if _within(t / v, PRICE_RANGE):
                return {'volume': v, 'price_per_unit': round(t / v, 3), 'total_cost': t,
                        'confidence': 'low' if prices else 'high'}

    result = {'confidence': 'low'}
    if volumes:
        result['volume'] = volumes[0]
    if prices:
        result['price_per_unit'] = prices[0]
    if totals:
        result['total_cost'] = max(totals)
    if 'volume' in result and 'price_per_unit' in result and 'total_cost' not in result:
        result['total_cost'] = round(result['volume'] * result['price_per_unit'], 2)
    elif 'price_per_unit' in result and 'total_cost' in result and 'volume' not in result:
        volume = round(result['total_cost'] / result['price_per_unit'], 3)
        if _within(volume, VOLUME_RANGE):
            result['volume'] = volume
    return result


def tesseract_available():
    return shutil.which('tesseract') is not None


def _prepare_image(data):
    """Upright, greyscale, enlarged, high-contrast PNG bytes for OCR."""
    from PIL import Image, ImageOps, UnidentifiedImageError
    try:
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img)
    except (UnidentifiedImageError, OSError) as e:
        raise ReceiptScanError('That file is not an image May can read.') from e
    img = img.convert('L')
    # Receipts photographed on a phone are large; thermal print is small.
    longest = max(img.size)
    if longest < 1800:
        scale = 1800 / longest
        img = img.resize((int(img.width * scale), int(img.height * scale)))
    elif longest > 3500:
        scale = 3500 / longest
        img = img.resize((int(img.width * scale), int(img.height * scale)))
    img = ImageOps.autocontrast(img, cutoff=2)
    out = io.BytesIO()
    img.save(out, format='PNG')
    return out.getvalue()


def ocr_image(data, timeout=40):
    if not data:
        raise ReceiptScanError('No photo was received.')
    if len(data) > MAX_IMAGE_BYTES:
        raise ReceiptScanError('That photo is too large (15 MB max).')
    if not tesseract_available():
        raise ReceiptScanError('Receipt scanning is not installed on this server.')
    png = _prepare_image(data)
    try:
        proc = subprocess.run(
            ['tesseract', 'stdin', 'stdout', '--psm', '6', '-l', 'eng'],
            input=png, capture_output=True, timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as e:
        raise ReceiptScanError('Reading the receipt took too long. Try a closer photo.') from e
    if proc.returncode != 0:
        raise ReceiptScanError('Could not read the receipt.')
    return proc.stdout.decode('utf-8', 'replace')


def scan_receipt(data):
    text = ocr_image(data)
    result = parse_receipt(text)
    result['text'] = text[:2000]
    return result


# --- General (non-fuel) receipts: shop, date and total -----------------------

_MONTHS = {m: i for i, m in enumerate(
    ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'], 1)}
_EXPENSE_TOTAL_RANGE = (0.01, 1_000_000)
_NOT_A_SHOP = re.compile(
    r'TOTAL|TAX|CHANGE|CASH|VISA|MASTERCARD|CARD|DEBIT|CREDIT|RECEIPT|INVOICE|THANK|WELCOME|TEL|PHONE|'
    r'WWW|HTTP|@|ORDER|TABLE|SERVER|DATE|TIME|STORE\s*#|\bNO\b', re.I)


def _valid_date(year, month, day, today=None):
    from datetime import date
    today = today or date.today()
    if year < 100:
        year += 2000
    try:
        found = date(year, month, day)
    except ValueError:
        return None
    if found.year < 2000 or found > date.fromordinal(today.toordinal() + 1):
        return None
    return found.isoformat()


def _find_date(text, today=None):
    t = text.upper()
    m = re.search(r'\b(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b', t)
    if m:
        d = _valid_date(int(m.group(1)), int(m.group(2)), int(m.group(3)), today)
        if d:
            return d
    for m in re.finditer(r'\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{2}|\d{4})\b', t):
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        # Month first (US) unless that is impossible.
        for month, day in ((a, b), (b, a)) if a <= 12 else ((b, a),):
            d = _valid_date(y, month, day, today)
            if d:
                return d
    m = re.search(r'\b(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[A-Z]*\.?\s+(\d{1,2}),?\s+(\d{4})\b', t)
    if m:
        return _valid_date(int(m.group(3)), _MONTHS[m.group(1)], int(m.group(2)), today)
    m = re.search(r'\b(\d{1,2})\s+(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[A-Z]*\.?,?\s+(\d{4})\b', t)
    if m:
        return _valid_date(int(m.group(3)), _MONTHS[m.group(2)], int(m.group(1)), today)
    return None


def _find_total(text):
    totals = []
    for raw in _clean(text or '').splitlines():
        line = raw.strip()
        if 'SUBTOTAL' in line or 'SUB TOTAL' in line or 'TAX' in line:
            continue
        if re.search(r'\b(?:TOTAL|AMOUNT\s*DUE|BALANCE\s*DUE|GRAND\s*TOTAL|AMT|SALE)\b', line):
            for m in re.finditer(r'(?<![\d.,])\d{1,6}[.,]\d{2}(?!\d)', line):
                value = _num(m.group(0))
                if value is not None and _within(value, _EXPENSE_TOTAL_RANGE):
                    totals.append(value)
    return max(totals) if totals else None


def _find_vendor(text):
    for raw in (text or '').splitlines()[:8]:
        line = re.sub(r'#\s*\d+', ' ', raw)
        line = re.sub(r'\s+', ' ', re.sub(r'[^\w &\'.,-]', ' ', line)).strip()
        letters = sum(c.isalpha() for c in line)
        if letters >= 3 and letters >= len(line) * 0.6 and not _NOT_A_SHOP.search(line):
            return line[:60]
    return None


def parse_expense_receipt(text, today=None):
    """{'vendor', 'date' (ISO), 'cost'} for whatever can be read; keys only when found."""
    found = {}
    vendor = _find_vendor(text)
    if vendor:
        found['vendor'] = vendor
    day = _find_date(text or '', today)
    if day:
        found['date'] = day
    total = _find_total(text)
    if total is not None:
        found['cost'] = total
    found['confidence'] = 'high' if len(found) == 3 else 'low'
    return found


def scan_expense_receipt(data):
    text = ocr_image(data)
    result = parse_expense_receipt(text)
    result['text'] = text[:2000]
    return result
