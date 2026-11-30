"""'At Casey's? Log your fill-up' push, triggered by Home Assistant.

Home Assistant's phone app knows when you stop at a place; an automation posts
your coordinates here, and if they match one of your saved stations May sends
a push that opens Quick Fuel Entry with that station already picked.
"""
import logging
from datetime import timedelta

from app.models import FuelLog, FuelStation
from app.services.station_lookup import distance_m
from app.utils import utcnow

logger = logging.getLogger(__name__)

MATCH_RADIUS_M = 150
QUIET_HOURS = 3          # at most one nudge per this many hours
RECENT_FILL_HOURS = 6    # no nudge if a fill-up was just logged


def nearest_saved_station(lat, lon, radius=MATCH_RADIUS_M):
    best, best_d = None, None
    for s in FuelStation.query.filter(FuelStation.latitude.isnot(None),
                                      FuelStation.longitude.isnot(None)).all():
        d = distance_m(lat, lon, s.latitude, s.longitude)
        if d <= radius and (best_d is None or d < best_d):
            best, best_d = s, d
    return best, best_d


def nudge(user, lat, lon, radius=MATCH_RADIUS_M):
    """Returns (sent: bool, reason, station)."""
    from app import db
    from app.services import push
    station, dist = nearest_saved_station(lat, lon, radius)
    if station is None:
        return False, 'no_station_nearby', None
    now = utcnow()
    if user.fillup_nudge_at and now - user.fillup_nudge_at < timedelta(hours=QUIET_HOURS):
        return False, 'recently_nudged', station
    vehicle_ids = [v.id for v in user.get_all_vehicles()]
    recent = FuelLog.query.filter(FuelLog.vehicle_id.in_(vehicle_ids),
                                  FuelLog.created_at >= now - timedelta(hours=RECENT_FILL_HOURS)).first() \
        if vehicle_ids else None
    if recent:
        return False, 'already_logged', station
    delivered = push.send_to_user(
        user, f'At {station.name}?', 'Tap to log your fill-up.',
        url=f'/fuel/quick?station_id={station.id}', tag='fillup-nudge')
    if not delivered:
        return False, 'no_push_devices', station
    user.fillup_nudge_at = now
    db.session.commit()
    return True, 'sent', station
