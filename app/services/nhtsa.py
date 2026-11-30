"""US vehicle data from NHTSA: VIN decoding (vPIC) and safety recalls.

Both APIs are free, public and need no key.
"""
import logging
import re
from datetime import datetime

import requests

logger = logging.getLogger(__name__)

VPIC_URL = 'https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues/{vin}?format=json'
RECALLS_URL = 'https://api.nhtsa.gov/recalls/recallsByVehicle'
RECALL_PAGE = 'https://www.nhtsa.gov/recalls?nhtsaId={campaign}'
TIMEOUT = 15
VIN_RE = re.compile(r'^[A-HJ-NPR-Z0-9]{17}$')


class NHTSAError(Exception):
    """Safe to show to the user."""


def clean_vin(vin):
    return re.sub(r'[\s-]', '', (vin or '')).upper()


def _fuel_type(primary, secondary, electrification):
    primary = (primary or '').lower()
    secondary = (secondary or '').lower()
    electrification = (electrification or '').upper()
    if 'PHEV' in electrification or 'PLUG-IN' in electrification:
        return 'plugin_hybrid'
    if 'BEV' in electrification or primary == 'electric':
        return 'electric'
    if 'HEV' in electrification or 'electric' in secondary:
        return 'hybrid'
    if 'flexible' in primary or 'e85' in primary or 'ethanol' in secondary:
        return 'e85'
    if 'diesel' in primary:
        return 'diesel'
    if 'compressed natural gas' in primary or primary == 'cng':
        return 'cng'
    if 'propane' in primary or 'lpg' in primary:
        return 'lpg'
    if 'hydrogen' in primary or 'fuel cell' in primary:
        return 'hydrogen'
    if 'gasoline' in primary:
        return 'petrol'
    return None


def _title(value):
    value = (value or '').strip()
    if not value:
        return None
    # "FORD" -> "Ford", but keep model names such as "F-150" or "CR-V" readable.
    return value.title() if value.isupper() and len(value) > 3 else value


def decode_vin(vin, http=requests):
    vin = clean_vin(vin)
    if not VIN_RE.match(vin):
        raise NHTSAError('A VIN is 17 letters and numbers (no I, O or Q).')
    try:
        resp = http.get(VPIC_URL.format(vin=vin), timeout=TIMEOUT)
        resp.raise_for_status()
        row = (resp.json().get('Results') or [{}])[0]
    except (requests.RequestException, ValueError) as e:
        logger.warning('vPIC lookup failed for %s: %s', vin, e)
        raise NHTSAError('The NHTSA VIN service could not be reached. Try again later.') from e

    codes = {c.strip() for c in str(row.get('ErrorCode') or '0').split(',')}
    if not row.get('Make') or not (codes & {'0', '1', '6', '14'}):
        raise NHTSAError(row.get('ErrorText') or 'NHTSA does not recognise that VIN.')

    year = row.get('ModelYear')
    displacement = row.get('DisplacementL')
    return {
        'vin': vin,
        'make': _title(row.get('Make')),
        'model': (row.get('Model') or '').strip() or None,
        'year': int(year) if str(year or '').isdigit() else None,
        'trim': (row.get('Trim') or '').strip() or None,
        'fuel_type': _fuel_type(row.get('FuelTypePrimary'), row.get('FuelTypeSecondary'),
                                row.get('ElectrificationLevel')),
        'engine': (f"{float(displacement):.1f} L" if displacement else None),
        'body': (row.get('BodyClass') or '').strip() or None,
    }


def _parse_date(value):
    """NHTSA sends day/month/year ("06/03/2019" is 6 March); accept ISO too."""
    if not value:
        return None
    value = str(value).strip()
    try:
        return datetime.strptime(value[:10], '%d/%m/%Y').date()
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(value[:10]).date()
    except ValueError:
        return None


def fetch_recalls(make, model, year, http=requests):
    """Recalls for a make/model/year as plain dicts. Tries the full model name,
    then its first word ("F-150 XLT" -> "F-150")."""
    if not (make and model and year):
        return []
    candidates = [model.strip()]
    first = model.strip().split()[0] if model.strip() else ''
    if first and first != candidates[0]:
        candidates.append(first)
    for name in candidates:
        try:
            resp = http.get(RECALLS_URL, params={'make': make, 'model': name, 'modelYear': year},
                            timeout=TIMEOUT)
            if resp.status_code == 400:
                continue  # NHTSA answers 400 for a model it does not know
            resp.raise_for_status()
            body = resp.json()
        except (requests.RequestException, ValueError) as e:
            raise NHTSAError('The NHTSA recall service could not be reached.') from e
        rows = body.get('results') or body.get('Results') or []
        if rows:
            return [{
                'campaign': r.get('NHTSACampaignNumber'),
                'component': r.get('Component'),
                'summary': r.get('Summary'),
                'consequence': r.get('Consequence'),
                'remedy': r.get('Remedy'),
                'report_date': _parse_date(r.get('ReportReceivedDate')),
                'park_it': bool(r.get('parkIt')),
                'park_outside': bool(r.get('parkOutSide') or r.get('parkOutside')),
            } for r in rows if r.get('NHTSACampaignNumber')]
    return []
