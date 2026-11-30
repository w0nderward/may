"""Turn "due at 45,000 miles" into "due around 14 December".

The driving rate comes from the vehicle's own recent fill-ups (the odometer
readings over the last few months), so a car that does 40 miles a day and
one that does 4 get very different dates for the same mileage.
"""
import logging
from datetime import date, timedelta

from app.models import FuelLog

logger = logging.getLogger(__name__)

WINDOW_DAYS = 120        # look back this far for the driving rate
MIN_SPAN_DAYS = 14       # need readings at least this far apart
MAX_FORECAST_DAYS = 730  # beyond two years the estimate is not worth showing
DEFAULT_LEAD_DAYS = 14


def daily_rate(vehicle, today=None):
    """Average distance (or hours) per day, in the vehicle's odometer unit."""
    today = today or date.today()
    since = today - timedelta(days=WINDOW_DAYS)
    logs = vehicle.fuel_logs.filter(FuelLog.date >= since, FuelLog.odometer.isnot(None)).order_by(
        FuelLog.date.asc(), FuelLog.odometer.asc()).all()
    points = [(log.date, log.odometer) for log in logs if log.odometer]
    if len(points) < 2:
        return None
    (d0, o0), (d1, o1) = points[0], points[-1]
    days = (d1 - d0).days
    if days < MIN_SPAN_DAYS or o1 <= o0:
        return None
    return (o1 - o0) / days


def forecast(schedule, vehicle=None, today=None):
    """{'date', 'by', 'rate', 'remaining'} or None.

    ``by`` is 'distance' when the mileage will come first and 'date' when a
    calendar interval comes first.
    """
    today = today or date.today()
    vehicle = vehicle or schedule.vehicle
    if vehicle is None or not schedule.next_due_odometer:
        return None
    try:
        current = vehicle.get_last_odometer()
        rate = daily_rate(vehicle, today)
    except Exception as e:  # never break a page over an estimate
        logger.warning('Forecast failed for schedule %s: %s', schedule.id, e)
        return None
    if not rate or not current:
        return None
    remaining = schedule.next_due_odometer - current
    if remaining <= 0:
        return {'date': today, 'by': 'distance', 'rate': rate, 'remaining': 0}
    days = remaining / rate
    if days > MAX_FORECAST_DAYS:
        return None
    by_distance = today + timedelta(days=round(days))
    if schedule.next_due_date and schedule.next_due_date < by_distance:
        return {'date': schedule.next_due_date, 'by': 'date', 'rate': rate, 'remaining': remaining}
    return {'date': by_distance, 'by': 'distance', 'rate': rate, 'remaining': remaining}


def notify_upcoming(today=None):
    """Daily: tell owners a mileage-based service is about two weeks away.

    Once per service cycle (the schedule's due_key), and only for owners who
    have not switched these alerts off.
    """
    from app import db
    from app.models import MaintenanceSchedule
    from app.services.notifications import NotificationService
    today = today or date.today()
    sent = 0
    schedules = MaintenanceSchedule.query.filter(
        MaintenanceSchedule.is_active.is_(True),
        MaintenanceSchedule.next_due_odometer.isnot(None)).all()
    for schedule in schedules:
        vehicle = schedule.vehicle
        if vehicle is None or vehicle.is_active is False:
            continue
        user = vehicle.owner
        if user is None or getattr(user, 'service_forecast_alerts', True) is False:
            continue
        if schedule.forecast_notified_key == schedule.due_key:
            continue
        est = forecast(schedule, vehicle, today)
        if not est or est['by'] != 'distance' or est['remaining'] <= 0:
            continue
        lead = schedule.remind_days_before or DEFAULT_LEAD_DAYS
        days_left = (est['date'] - today).days
        if days_left > lead:
            continue
        unit = vehicle.get_effective_odometer_unit() if hasattr(vehicle, 'get_effective_odometer_unit') else ''
        title = f'{vehicle.name}: {schedule.name} due in about {max(days_left, 1)} days'
        message = (f'At your recent driving (about {est["rate"]:.0f} {unit}/day) you will reach '
                   f'{schedule.next_due_odometer:,.0f} {unit} around {est["date"]:%b %d}. '
                   f'{est["remaining"]:,.0f} {unit} to go.')
        try:
            NotificationService.send_notification(user, title, message, url='/maintenance/')
        except Exception as e:
            logger.warning('Service forecast notification failed: %s', e)
            continue
        schedule.forecast_notified_key = schedule.due_key
        db.session.commit()
        sent += 1
    return sent
