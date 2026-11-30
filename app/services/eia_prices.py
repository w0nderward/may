"""Weekly average US retail fuel prices from the U.S. Energy Information
Administration (EIA), for comparing what you paid against your area.

Needs a free API key (https://www.eia.gov/opendata/register.php). Prices are
cached in AppSettings and refreshed at most every 12 hours.
"""
import json
import logging
import time

import requests

logger = logging.getLogger(__name__)

API_URL = 'https://api.eia.gov/v2/petroleum/pri/gnd/data/'
SETTING_KEY = 'eia_api_key'
SETTING_REGION = 'eia_region'
SETTING_CACHE = 'eia_price_cache'
CACHE_TTL = 12 * 3600
TIMEOUT = 8

# EIA "duoarea" codes for the weekly retail survey.
REGIONS = [
    ('NUS', 'U.S. average'),
    ('R10', 'East Coast'), ('R1X', 'New England'), ('R1Y', 'Central Atlantic'),
    ('R1Z', 'Lower Atlantic'), ('R20', 'Midwest'), ('R30', 'Gulf Coast'),
    ('R40', 'Rocky Mountain'), ('R50', 'West Coast'), ('R5XCA', 'West Coast less California'),
    ('SCA', 'California'), ('SCO', 'Colorado'), ('SFL', 'Florida'), ('SMA', 'Massachusetts'),
    ('SMN', 'Minnesota'), ('SNY', 'New York'), ('SOH', 'Ohio'), ('STX', 'Texas'),
    ('SWA', 'Washington'),
    ('YBOS', 'Boston'), ('YORD', 'Chicago'), ('YCLE', 'Cleveland'), ('YDEN', 'Denver'),
    ('Y44HO', 'Houston'), ('Y05LA', 'Los Angeles'), ('YMIA', 'Miami'),
    ('Y35NY', 'New York City'), ('Y05SF', 'San Francisco'), ('Y48SE', 'Seattle'),
]
REGION_NAMES = dict(REGIONS)

PRODUCTS = {'regular': 'EPMR', 'midgrade': 'EPMM', 'premium': 'EPMP', 'diesel': 'EPD2D'}

LITRES_PER_US_GAL = 3.785411784
LITRES_PER_UK_GAL = 4.54609


class EIAError(Exception):
    pass


def product_for(fuel_type, fuel_grade=None):
    fuel_type = (fuel_type or '').lower()
    grade = (fuel_grade or '').lower()
    if fuel_type == 'diesel':
        return 'EPD2D'
    if fuel_type in ('petrol', 'hybrid', 'plugin_hybrid', 'e85', ''):
        if 'premium' in grade or grade in ('93', '91', 'super'):
            return 'EPMP'
        if 'mid' in grade or grade == '89':
            return 'EPMM'
        return 'EPMR'
    return None  # electric, lpg, cng... not in the survey


def per_us_gallon_to(volume_unit, price):
    """Convert a $/US-gallon price into May's volume unit."""
    if volume_unit == 'L':
        return price / LITRES_PER_US_GAL
    if volume_unit == 'gal':  # imperial gallon
        return price * LITRES_PER_UK_GAL / LITRES_PER_US_GAL
    return price


def fetch_latest(api_key, region, product, http=requests):
    params = {
        'api_key': api_key,
        'frequency': 'weekly',
        'data[0]': 'value',
        'facets[duoarea][]': region,
        'facets[product][]': product,
        'sort[0][column]': 'period',
        'sort[0][direction]': 'desc',
        'offset': 0,
        'length': 1,
    }
    try:
        resp = http.get(API_URL, params=params, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise EIAError(f'EIA could not be reached: {e}') from e
    if resp.status_code == 403:
        raise EIAError('EIA rejected the API key.')
    if resp.status_code != 200:
        raise EIAError(f'EIA answered HTTP {resp.status_code}.')
    try:
        rows = resp.json()['response']['data']
    except (ValueError, KeyError, TypeError) as e:
        raise EIAError('EIA sent an unexpected answer.') from e
    if not rows:
        raise EIAError('EIA has no price for that area and fuel.')
    row = rows[0]
    try:
        value = float(row['value'])
    except (KeyError, TypeError, ValueError) as e:
        raise EIAError('EIA sent a price May could not read.') from e
    return {'price': value, 'period': row.get('period'), 'region': region, 'product': product}


def _load_cache():
    from app.models import AppSettings
    try:
        return json.loads(AppSettings.get(SETTING_CACHE) or '{}')
    except ValueError:
        return {}


def _save_cache(cache):
    from app.models import AppSettings
    AppSettings.set(SETTING_CACHE, json.dumps(cache))


def is_configured():
    from app.models import AppSettings
    return bool(AppSettings.get(SETTING_KEY))


def get_average(fuel_type, fuel_grade=None, allow_fetch=True):
    """{'price' ($/US gal), 'period', 'region', 'region_name'} or None."""
    from app.models import AppSettings
    api_key = AppSettings.get(SETTING_KEY)
    product = product_for(fuel_type, fuel_grade)
    if not api_key or not product:
        return None
    region = AppSettings.get(SETTING_REGION) or 'NUS'
    key = f'{region}:{product}'
    cache = _load_cache()
    entry = cache.get(key)
    fresh = entry and time.time() - entry.get('fetched_at', 0) < CACHE_TTL
    if not fresh and allow_fetch:
        try:
            entry = fetch_latest(api_key, region, product)
            entry['fetched_at'] = time.time()
            cache[key] = entry
            _save_cache(cache)
        except EIAError as e:
            logger.warning('EIA price fetch failed: %s', e)
    if not entry:
        return None
    return {**entry, 'region_name': REGION_NAMES.get(entry['region'], entry['region'])}


def compare(price_per_unit, volume_unit, currency, fuel_type, fuel_grade=None, allow_fetch=True):
    """How a paid price sits against the area average, in the user's units.

    Returns None unless the user works in US dollars and EIA is configured.
    """
    if price_per_unit is None or (currency or '').upper() != 'USD':
        return None
    avg = get_average(fuel_type, fuel_grade, allow_fetch=allow_fetch)
    if not avg:
        return None
    average = per_us_gallon_to(volume_unit, avg['price'])
    return {
        'average': round(average, 3),
        'difference': round(price_per_unit - average, 3),
        'region_name': avg['region_name'],
        'period': avg['period'],
    }


def refresh_all():
    """Warm the cache for every product in the configured area (scheduler)."""
    if not is_configured():
        return 0
    count = 0
    for fuel_type, grade in (('petrol', None), ('petrol', 'midgrade'), ('petrol', 'premium'), ('diesel', None)):
        if get_average(fuel_type, grade, allow_fetch=True):
            count += 1
    return count
