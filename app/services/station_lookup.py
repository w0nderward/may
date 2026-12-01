"""Find the fuel station you are standing at.

Two sources, best first:

* Google Places (New), when an admin has saved an API key: names, addresses
  and, for many US stations, the last known price of each fuel. This is a
  paid Google tier (Nearby Search Enterprise + Atmosphere).
* OpenStreetMap through the public Overpass API: free, no key, names, brands
  and addresses but no prices.

Results are merged with the user's saved stations, and when it is not clear
which station the user is at, the caller gets a short list to choose from.
"""
import logging
import math
import threading
import time

import requests

logger = logging.getLogger(__name__)

OVERPASS_URL = 'https://overpass-api.de/api/interpreter'
PLACES_URL = 'https://places.googleapis.com/v1/places:searchNearby'
SETTING_GOOGLE_KEY = 'google_places_api_key'
USER_AGENT = 'May-vehicle-manager/1.0 (self-hosted)'
TIMEOUT = 10
SEARCH_RADIUS_M = 500
CACHE_TTL = 300          # a pump stop rarely lasts longer than this

# When the closest station is this near, and the runner-up clearly further,
# we pick it without asking.
CONFIDENT_M = 80
RUNNER_UP_M = 150
SAVED_MATCH_M = 120      # a saved station within this distance is "the same place"

GOOGLE_FUEL = {
    'REGULAR_UNLEADED': 'regular', 'MIDGRADE': 'midgrade', 'PREMIUM': 'premium',
    'DIESEL': 'diesel', 'TRUCK_DIESEL': 'diesel', 'E85': 'e85', 'E80': 'e85',
    'LPG': 'lpg', 'BIO_DIESEL': 'biodiesel', 'METHANE': 'cng',
    'SP91': 'regular', 'SP91_E10': 'regular', 'SP92': 'regular', 'SP95': 'regular',
    'SP95_E10': 'regular', 'SP98': 'premium', 'SP99': 'premium', 'SP100': 'premium',
}

_cache = {}
_cache_lock = threading.Lock()


class LookupError_(Exception):
    pass


def distance_m(lat1, lon1, lat2, lon2):
    r = math.pi / 180
    a = (math.sin((lat2 - lat1) * r / 2) ** 2
         + math.cos(lat1 * r) * math.cos(lat2 * r) * math.sin((lon2 - lon1) * r / 2) ** 2)
    return 12742000 * math.asin(math.sqrt(a))


# -- OpenStreetMap -----------------------------------------------------------

def osm_nearby(lat, lon, radius=SEARCH_RADIUS_M, http=requests):
    query = (f'[out:json][timeout:{TIMEOUT}];'
             f'nwr(around:{int(radius)},{lat:.6f},{lon:.6f})["amenity"="fuel"];'
             'out center tags 25;')
    try:
        resp = http.post(OVERPASS_URL, data={'data': query},
                         headers={'User-Agent': USER_AGENT}, timeout=TIMEOUT + 5)
        resp.raise_for_status()
        elements = resp.json().get('elements', [])
    except (requests.RequestException, ValueError) as e:
        raise LookupError_(f'OpenStreetMap lookup failed: {e}') from e

    out = []
    for el in elements:
        tags = el.get('tags') or {}
        e_lat = el.get('lat') or (el.get('center') or {}).get('lat')
        e_lon = el.get('lon') or (el.get('center') or {}).get('lon')
        if e_lat is None or e_lon is None:
            continue
        brand = tags.get('brand') or tags.get('operator')
        name = tags.get('name') or brand or 'Fuel station'
        street = ' '.join(p for p in (tags.get('addr:housenumber'), tags.get('addr:street')) if p)
        out.append({
            'source': 'openstreetmap',
            'external_id': f"{el.get('type', 'node')}/{el.get('id')}",
            'name': name[:100],
            'brand': (brand or '')[:50] or None,
            'address': street[:255] or None,
            'city': tags.get('addr:city'),
            'postcode': tags.get('addr:postcode'),
            'lat': float(e_lat), 'lon': float(e_lon),
            'prices': {},
        })
    return out


# -- Google Places -------------------------------------------------------------

def _money(price):
    if not price:
        return None
    try:
        return int(price.get('units') or 0) + int(price.get('nanos') or 0) / 1e9
    except (TypeError, ValueError):
        return None


def _component(components, kind, short=False):
    for c in components or []:
        if kind in (c.get('types') or []):
            return c.get('shortText' if short else 'longText')
    return None


def google_nearby(lat, lon, api_key, radius=SEARCH_RADIUS_M, http=requests):
    body = {
        'includedTypes': ['gas_station'],
        'maxResultCount': 10,
        'rankPreference': 'DISTANCE',
        'locationRestriction': {'circle': {'center': {'latitude': lat, 'longitude': lon},
                                           'radius': float(radius)}},
    }
    headers = {
        'X-Goog-Api-Key': api_key,
        'X-Goog-FieldMask': 'places.id,places.displayName,places.location,'
                            'places.addressComponents,places.shortFormattedAddress,places.fuelOptions',
        'Content-Type': 'application/json',
    }
    try:
        resp = http.post(PLACES_URL, json=body, headers=headers, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise LookupError_(f'Google Places could not be reached: {e}') from e
    if resp.status_code in (400, 401, 403):
        try:
            detail = resp.json().get('error', {}).get('message')
        except ValueError:
            detail = None
        raise LookupError_(f'Google Places refused the request: {detail or resp.status_code}')
    if resp.status_code != 200:
        raise LookupError_(f'Google Places answered HTTP {resp.status_code}')
    try:
        places = resp.json().get('places', [])
    except ValueError as e:
        raise LookupError_('Google Places sent an unexpected answer') from e

    out = []
    for p in places:
        loc = p.get('location') or {}
        if 'latitude' not in loc:
            continue
        comps = p.get('addressComponents')
        street = ' '.join(x for x in (_component(comps, 'street_number'),
                                      _component(comps, 'route', short=True)) if x)
        prices, updated = {}, None
        for fp in (p.get('fuelOptions') or {}).get('fuelPrices') or []:
            kind = GOOGLE_FUEL.get(fp.get('type'))
            value = _money(fp.get('price'))
            if kind and value and kind not in prices:
                prices[kind] = round(value, 3)
                updated = max(filter(None, (updated, fp.get('updateTime'))), default=None)
        name = (p.get('displayName') or {}).get('text') or 'Fuel station'
        out.append({
            'source': 'google_places',
            'external_id': (p.get('id') or '')[:64] or None,
            'name': name[:100],
            'brand': None,
            'address': (street or p.get('shortFormattedAddress') or '')[:255] or None,
            'city': _component(comps, 'locality') or _component(comps, 'postal_town'),
            'postcode': _component(comps, 'postal_code'),
            'lat': float(loc['latitude']), 'lon': float(loc['longitude']),
            'prices': prices,
            'prices_updated': updated,
        })
    return out


# -- recognising a station you already saved ------------------------------------

_GENERIC = {'gas', 'station', 'fuel', 'fuels', 'inc', 'llc', 'co', 'the', 'store', 'stores',
            'mart', 'food', 'foods', 'petrol', 'service', 'center', 'centre', 'and'}
_ADDRESS_WORDS = {
    'street': 'st', 'avenue': 'ave', 'av': 'ave', 'road': 'rd', 'drive': 'dr', 'boulevard': 'blvd',
    'highway': 'hwy', 'lane': 'ln', 'court': 'ct', 'place': 'pl', 'parkway': 'pkwy', 'route': 'rte',
    'north': 'n', 'south': 's', 'east': 'e', 'west': 'w', 'suite': '', 'ste': '',
}


def normalize_name(name):
    """"Casey's General Store #2154" -> "caseys general"."""
    import re
    words = re.sub(r"[#№]\s*\d+|[^a-z0-9 ]", ' ', (name or '').lower().replace("'", '')).split()
    return ' '.join(w for w in words if w not in _GENERIC and not w.isdigit())


def normalize_address(address):
    """"1200 North State Street" -> "1200 n state st"."""
    import re
    words = re.sub(r'[^a-z0-9 ]', ' ', (address or '').lower()).split()
    words = [_ADDRESS_WORDS.get(w, w) for w in words]
    return ' '.join(w for w in words if w)


def names_match(a, b):
    a, b = normalize_name(a), normalize_name(b)
    return bool(a and b) and (a == b or a in b or b in a)


def addresses_match(a, b):
    a, b = normalize_address(a), normalize_address(b)
    if not a or not b:
        return False
    if a == b:
        return True
    # Same house number and the same first street word: "1200 n state st" vs "1200 state"
    pa, pb = a.split(), b.split()
    if pa[0].isdigit() and pa[0] == pb[0]:
        sa = [w for w in pa[1:] if len(w) > 2]
        sb = [w for w in pb[1:] if len(w) > 2]
        return bool(sa and sb and sa[0] == sb[0])
    return False


def same_place(saved, place):
    """Is ``place`` (a lookup result) the saved station? Uses, in order: the
    provider's id, the location, the street address, and, for a saved station
    with no location, the name."""
    ext = getattr(saved, 'external_id', None)
    if ext and ext == place.get('external_id'):
        return True
    if saved.latitude is not None and saved.longitude is not None:
        return distance_m(saved.latitude, saved.longitude, place['lat'], place['lon']) <= SAVED_MATCH_M
    if getattr(saved, 'address', None) and place.get('address'):
        return addresses_match(saved.address, place['address'])
    return names_match(saved.name, place.get('name')) or (
        bool(place.get('brand')) and names_match(saved.name, place['brand']))


def match_saved(place, saved_stations, used=()):
    """The saved station this place is, or None. A name-only match must be
    the only saved station of that name without a location, so one "Casey's"
    is not confused with another across town."""
    exact = [s for s in saved_stations if s.id not in used and same_place(s, place)]
    located = [s for s in exact if s.latitude is not None or
               (getattr(s, 'external_id', None) and s.external_id == place.get('external_id'))]
    if located:
        return located[0]
    by_address = [s for s in exact if getattr(s, 'address', None) and place.get('address')]
    if by_address:
        return by_address[0]
    return exact[0] if len(exact) == 1 else None


DUPLICATE_NEAR_M = 120


def is_duplicate(a, b):
    if a.external_id and a.external_id == b.external_id:
        return True
    if (None not in (a.latitude, a.longitude, b.latitude, b.longitude)
            and distance_m(a.latitude, a.longitude, b.latitude, b.longitude) <= DUPLICATE_NEAR_M):
        return True
    if a.address and b.address and addresses_match(a.address, b.address):
        return True
    # Same name where at least one has no location to tell them apart
    if names_match(a.name, b.name) and (a.latitude is None or b.latitude is None):
        if a.city and b.city and a.city.strip().lower() != b.city.strip().lower():
            return False
        return True
    return False


def likely_duplicates(stations):
    """[(keep, drop), ...]: keep the more-used (then older) station of each pair."""
    pairs, seen = [], set()
    for i, a in enumerate(stations):
        for b in stations[i + 1:]:
            if a.id in seen or b.id in seen or not is_duplicate(a, b):
                continue
            keep, drop = sorted((a, b), key=lambda s: (-(s.times_used or 0), s.id))
            pairs.append((keep, drop))
            seen.add(drop.id)
    return pairs


# -- putting it together -----------------------------------------------------

def _cached(key, fn):
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_TTL:
            return hit[1]
    value = fn()
    with _cache_lock:
        _cache[key] = (now, value)
        if len(_cache) > 200:
            for k in sorted(_cache, key=lambda k: _cache[k][0])[:100]:
                _cache.pop(k, None)
    return value


def find_nearby(lat, lon, saved_stations=(), google_key=None, last_prices=None, http=requests):
    """Candidates near (lat, lon), closest first, plus the one to auto-pick.

    ``saved_stations``: FuelStation-like objects with id/name/latitude/longitude.
    ``last_prices``: {station_id: {fuel: price}} from the user's own history,
    used when the live source has no price.
    Returns {'candidates': [...], 'auto': index or None, 'source': ..., 'warning': ...}.
    """
    last_prices = last_prices or {}
    warning = None
    source = 'google_places' if google_key else 'openstreetmap'
    key = (source, round(lat, 3), round(lon, 3))
    try:
        if google_key:
            places = _cached(key, lambda: google_nearby(lat, lon, google_key, http=http))
        else:
            places = _cached(key, lambda: osm_nearby(lat, lon, http=http))
    except LookupError_ as e:
        logger.warning('%s', e)
        places, warning = [], str(e)
        if google_key:  # fall back to the free source
            try:
                places = _cached(('openstreetmap',) + key[1:], lambda: osm_nearby(lat, lon, http=http))
                source = 'openstreetmap'
            except LookupError_ as e2:
                warning = str(e2)

    candidates = []
    used_saved = set()
    for place in places:
        place = dict(place)
        place['distance_m'] = round(distance_m(lat, lon, place['lat'], place['lon']))
        match = match_saved(place, saved_stations, used_saved)
        place['saved_station_id'] = match.id if match else None
        place['adds_location'] = bool(match and match.latitude is None)
        if match:
            used_saved.add(match.id)
            place['name'] = match.name
        place['price_origin'] = 'live' if place.get('prices') else None
        if not place.get('prices') and match and last_prices.get(match.id):
            place['prices'] = last_prices[match.id]
            place['price_origin'] = 'last_paid'
        candidates.append(place)

    # Saved stations with a location the live source did not return.
    for s in saved_stations:
        if s.id in used_saved or s.latitude is None or s.longitude is None:
            continue
        d = distance_m(lat, lon, s.latitude, s.longitude)
        if d <= SEARCH_RADIUS_M:
            candidates.append({
                'source': 'saved', 'external_id': None, 'name': s.name,
                'brand': getattr(s, 'brand', None), 'address': getattr(s, 'address', None),
                'city': getattr(s, 'city', None), 'postcode': getattr(s, 'postcode', None),
                'lat': s.latitude, 'lon': s.longitude, 'distance_m': round(d),
                'saved_station_id': s.id,
                'prices': last_prices.get(s.id, {}),
                'price_origin': 'last_paid' if last_prices.get(s.id) else None,
            })

    candidates.sort(key=lambda c: c['distance_m'])
    candidates = candidates[:6]
    auto = None
    if candidates and candidates[0]['distance_m'] <= CONFIDENT_M:
        if len(candidates) == 1 or candidates[1]['distance_m'] >= max(RUNNER_UP_M, 2 * candidates[0]['distance_m']):
            auto = 0
    return {'candidates': candidates, 'auto': auto, 'source': source, 'warning': warning}


def price_for(candidate, fuel_type, fuel_grade=None):
    """The candidate's price for a vehicle's fuel, or None."""
    prices = candidate.get('prices') or {}
    fuel_type = (fuel_type or '').lower()
    grade = (fuel_grade or '').lower()
    if fuel_type == 'diesel':
        return prices.get('diesel')
    if fuel_type == 'e85':
        return prices.get('e85')
    if 'premium' in grade:
        return prices.get('premium')
    if 'mid' in grade:
        return prices.get('midgrade')
    return prices.get('regular') or prices.get('petrol')
