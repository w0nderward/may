"""Keep each vehicle's NHTSA recall list up to date and tell owners about new ones."""
import logging
from datetime import timedelta

from app import db
from app.models import AppSettings, Vehicle, VehicleRecall
from app.services import nhtsa
from app.utils import utcnow

logger = logging.getLogger(__name__)

SETTING_ENABLED = 'nhtsa_recalls_enabled'
SETTING_LAST_RUN = 'nhtsa_recalls_last_run'
RECHECK_EVERY = timedelta(days=1)


def auto_check_enabled():
    return AppSettings.get(SETTING_ENABLED) == 'true'


def can_check(vehicle):
    return bool(vehicle.make and vehicle.model and vehicle.year)


def check_vehicle(vehicle, notify=True):
    """Fetch recalls and store new ones. Returns the newly found VehicleRecall rows.

    The first check of a vehicle only records what is already out there; the
    owner sees it on the vehicle page. Later checks notify about new campaigns.
    """
    if not can_check(vehicle):
        return []
    rows = nhtsa.fetch_recalls(vehicle.make, vehicle.model, vehicle.year)
    known = {r.campaign for r in vehicle.recalls}
    first_check = vehicle.recalls_checked_at is None
    new = []
    for row in rows:
        if row['campaign'] in known:
            continue
        recall = VehicleRecall(vehicle_id=vehicle.id, **row)
        db.session.add(recall)
        known.add(row['campaign'])
        new.append(recall)
    vehicle.recalls_checked_at = utcnow()
    db.session.commit()

    if new and notify and not first_check:
        _notify(vehicle, new)
    return new


def _notify(vehicle, recalls):
    from app.services.notifications import NotificationService
    urgent = any(r.park_it or r.park_outside for r in recalls)
    title = (f'URGENT recall: {vehicle.name}' if urgent
             else f'New safety recall: {vehicle.name}')
    lines = [f'{r.campaign}: {r.component or "Recall"} ({r.url})' for r in recalls]
    if urgent:
        lines.insert(0, 'NHTSA advises parking this vehicle (or parking it outside) until repaired.')
    message = '\n'.join(lines)
    people = {vehicle.owner, *vehicle.shared_users}
    for user in people:
        if user is None:
            continue
        try:
            NotificationService.send_notification(user, title, message,
                                                  url=f'/vehicles/{vehicle.id}#recalls')
        except Exception as e:
            logger.warning('Recall notification to %s failed: %s', user.username, e)


def check_all_if_due():
    """Scheduler entry point: at most once a day, when the admin has enabled it."""
    if not auto_check_enabled():
        return None
    last = AppSettings.get(SETTING_LAST_RUN)
    now = utcnow()
    if last:
        try:
            from datetime import datetime
            if now - datetime.fromisoformat(last) < RECHECK_EVERY:
                return None
        except ValueError:
            pass
    stats = {'vehicles': 0, 'new': 0, 'errors': 0}
    for vehicle in Vehicle.query.filter(Vehicle.is_active.isnot(False)).all():
        if not can_check(vehicle):
            continue
        try:
            stats['new'] += len(check_vehicle(vehicle))
            stats['vehicles'] += 1
        except nhtsa.NHTSAError as e:
            db.session.rollback()
            stats['errors'] += 1
            logger.warning('Recall check failed for vehicle %s: %s', vehicle.id, e)
    AppSettings.set(SETTING_LAST_RUN, now.isoformat())
    return stats
