"""Warn when a full tank's fuel economy is clearly worse than usual.

A sudden drop is often the first sign of low tyre pressure, a dragging brake
or a sensor fault, so it is worth a nudge. The comparison uses the median of
the vehicle's recent full-tank figures, which shrugs off the odd strange tank.
"""
import logging
from statistics import median

from app.models import FuelLog

logger = logging.getLogger(__name__)

HISTORY = 6          # previous full tanks to compare against
MIN_HISTORY = 3      # need at least this many to say anything


def _recent_consumptions(log, volume_unit):
    """L/100km-style figures (higher = worse) for the full tanks before ``log``."""
    previous = FuelLog.query.filter(
        FuelLog.vehicle_id == log.vehicle_id,
        FuelLog.is_full_tank.is_(True),
        FuelLog.odometer < log.odometer,
        FuelLog.id != log.id,
    ).order_by(FuelLog.odometer.desc()).limit(HISTORY * 2).all()
    values = []
    for prev in previous:
        if prev.effective_fuel_type != log.effective_fuel_type:
            continue
        value = prev.get_consumption('L/100km', volume_unit)
        if value:
            values.append((prev, value))
        if len(values) >= HISTORY:
            break
    return values


def check(log, user):
    """Return a dict describing the drop, or None. Never raises."""
    try:
        threshold = getattr(user, 'economy_alert_threshold', 15) or 0
        if threshold <= 0 or not log.is_full_tank:
            return None
        volume_unit = user.volume_unit or 'L'
        current = log.get_consumption('L/100km', volume_unit)
        if not current:
            return None
        history = _recent_consumptions(log, volume_unit)
        if len(history) < MIN_HISTORY:
            return None
        usual = median(v for _, v in history)
        worse_pct = (current / usual - 1) * 100
        if worse_pct < threshold:
            return None

        unit = log.vehicle.get_consumption_unit() if hasattr(log.vehicle, 'get_consumption_unit') else None
        unit = unit or user.consumption_unit or 'L/100km'
        shown_now = log.get_consumption(unit, volume_unit)
        shown_usual = median(p.get_consumption(unit, volume_unit) for p, _ in history)
        return {
            'url': f'/vehicles/{log.vehicle_id}',
            'vehicle': log.vehicle.name,
            'worse_pct': round(worse_pct),
            'current': round(shown_now, 1) if shown_now else None,
            'usual': round(shown_usual, 1) if shown_usual else None,
            'unit': unit,
        }
    except Exception as e:  # an alert must never break saving a fill-up
        logger.warning('Economy check failed for log %s: %s', getattr(log, 'id', '?'), e)
        return None


def notify(drop, user):
    from flask_babel import gettext as _
    from app.services.notifications import NotificationService
    title = _('%(vehicle)s: fuel economy down %(pct)s%%', vehicle=drop['vehicle'], pct=drop['worse_pct'])
    message = _(
        'Your last full tank worked out at %(now)s %(unit)s against a usual %(usual)s %(unit)s. '
        'Worth checking tyre pressures, brakes and for warning lights.',
        now=drop['current'], usual=drop['usual'], unit=drop['unit'])
    try:
        NotificationService.send_notification(user, title, message,
                                              url=drop.get('url'))
    except Exception as e:
        logger.warning('Economy alert notification failed: %s', e)
    return title
