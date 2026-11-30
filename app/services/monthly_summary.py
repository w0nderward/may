"""A short push on the 1st: last month's fill-ups, spending and economy."""
import logging
from datetime import date, timedelta
from statistics import mean

from app.models import AppSettings, Expense, FuelLog, User, get_currency_symbol

logger = logging.getLogger(__name__)

SETTING_LAST = 'monthly_summary_last_sent'   # "YYYY-MM" of the month summarised


def _month_bounds(year, month):
    start = date(year, month, 1)
    end = date(year + (month == 12), month % 12 + 1, 1)
    return start, end


def previous_month(today):
    first = today.replace(day=1)
    last = first - timedelta(days=1)
    return last.year, last.month


def _economy(vehicle, user, start, end):
    """Mean full-tank economy in the user's unit, plus an L/100km figure for
    comparing direction (lower = better), or (None, None)."""
    logs = vehicle.fuel_logs.filter(FuelLog.date >= start, FuelLog.date < end,
                                    FuelLog.is_full_tank.is_(True)).all()
    shown, raw = [], []
    for log in logs:
        value = log.get_consumption(user.consumption_unit or 'L/100km', user.volume_unit or 'L')
        base = log.get_consumption('L/100km', user.volume_unit or 'L')
        if value and base:
            shown.append(value)
            raw.append(base)
    if not shown:
        return None, None
    return mean(shown), mean(raw)


def build(user, year, month):
    start, end = _month_bounds(year, month)
    py, pm = (year - 1, 12) if month == 1 else (year, month - 1)
    pstart, pend = _month_bounds(py, pm)
    vehicles = [v for v in user.get_all_vehicles() if v.is_active is not False]
    ids = [v.id for v in vehicles]
    if not ids:
        return None

    fills = FuelLog.query.filter(FuelLog.vehicle_id.in_(ids), FuelLog.date >= start, FuelLog.date < end).all()
    fuel_cost = sum(f.total_cost or 0 for f in fills)
    volume = sum(f.volume or 0 for f in fills)
    other = sum(e.cost or 0 for e in Expense.query.filter(
        Expense.vehicle_id.in_(ids), Expense.date >= start, Expense.date < end).all())
    prev_fuel = sum(f.total_cost or 0 for f in FuelLog.query.filter(
        FuelLog.vehicle_id.in_(ids), FuelLog.date >= pstart, FuelLog.date < pend).all())
    if not fills and not other:
        return None

    lines = []
    for v in vehicles:
        now, now_raw = _economy(v, user, start, end)
        if now is None:
            continue
        line = f'{v.name}: {now:.1f} {user.consumption_unit or "L/100km"}'
        before, before_raw = _economy(v, user, pstart, pend)
        if before_raw:
            change = (before_raw - now_raw) / before_raw * 100   # positive = better
            if abs(change) >= 1:
                line += f', {abs(change):.0f}% {"better" if change > 0 else "worse"} than last month'
        lines.append(line)

    symbol = get_currency_symbol(user.currency)
    unit = user.volume_unit or 'L'
    month_name = start.strftime('%B')
    title = f'{month_name}: {len(fills)} fill-up{"s" if len(fills) != 1 else ""}, {symbol}{fuel_cost:,.0f} on fuel'
    parts = [f'{volume:,.1f} {unit} of fuel for {symbol}{fuel_cost:,.2f}.']
    if prev_fuel:
        diff = fuel_cost - prev_fuel
        parts.append(f'That is {symbol}{abs(diff):,.2f} {"more" if diff > 0 else "less"} than last month.')
    if other:
        parts.append(f'Other vehicle costs: {symbol}{other:,.2f}.')
    parts.extend(lines)
    return {'title': title, 'message': '\n'.join(parts), 'fills': len(fills),
            'fuel_cost': fuel_cost, 'other': other}


def send_if_due(today=None):
    """Scheduler entry point: once, on or after the 1st, for last month."""
    from app.services.notifications import NotificationService
    today = today or date.today()
    year, month = previous_month(today)
    key = f'{year:04d}-{month:02d}'
    if AppSettings.get(SETTING_LAST) == key:
        return None
    AppSettings.set(SETTING_LAST, key)   # set first: never send twice
    sent = 0
    for user in User.query.all():
        if getattr(user, 'monthly_summary', True) is False:
            continue
        try:
            summary = build(user, year, month)
            if summary:
                NotificationService.send_notification(user, summary['title'], summary['message'],
                                                      url='/fuel/')
                sent += 1
        except Exception as e:
            logger.warning('Monthly summary for %s failed: %s', user.username, e)
    return sent
