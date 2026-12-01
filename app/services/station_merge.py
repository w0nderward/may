"""Merge duplicate fuel stations, and spot likely duplicates."""
from sqlalchemy import func

from app import db
from app.models import FuelLog, FuelPriceHistory, FuelStation
from app.services.station_lookup import is_duplicate, likely_duplicates  # noqa: F401 (re-exported)


def _display_names(station):
    """How fill-ups may refer to a station: "Casey's" or "Casey's (Casey's)"."""
    names = {station.name}
    if station.brand:
        names.add(f'{station.name} ({station.brand})')
    return names


def merge(source, target):
    """Fold ``source`` into ``target`` and delete ``source``.

    Price history moves across, fill-ups that name the source are renamed to
    the target, and the target keeps its own details but gains any the source
    had that it lacks. Returns a summary dict."""
    if source.id == target.id:
        raise ValueError('A station cannot be merged into itself.')

    prices = FuelPriceHistory.query.filter_by(station_id=source.id).update(
        {'station_id': target.id}, synchronize_session=False)

    renamed = 0
    target_plain = target.name
    target_branded = f'{target.name} ({target.brand})' if target.brand else target.name
    source_branded = f'{source.name} ({source.brand})' if source.brand else None
    for old in _display_names(source):
        new = target_branded if (source_branded and old == source_branded) else target_plain
        if old == new:
            continue
        renamed += FuelLog.query.filter(func.lower(FuelLog.station) == old.lower()).update(
            {'station': new}, synchronize_session=False)

    for field in ('brand', 'address', 'city', 'postcode'):
        if not getattr(target, field) and getattr(source, field):
            setattr(target, field, getattr(source, field))
    if (target.latitude is None or target.longitude is None) and source.latitude is not None:
        target.latitude, target.longitude = source.latitude, source.longitude
    # The price-source link is unique per user, so it can only move once the
    # source station is gone.
    link = (source.price_source, source.external_id) if source.external_id else None
    if source.notes:
        target.notes = f'{target.notes}\n{source.notes}' if target.notes else source.notes
    target.times_used = (target.times_used or 0) + (source.times_used or 0)
    if source.last_used and (not target.last_used or source.last_used > target.last_used):
        target.last_used = source.last_used
    target.is_favorite = bool(target.is_favorite or source.is_favorite)

    db.session.delete(source)
    db.session.flush()
    if link and not target.external_id:
        taken = FuelStation.query.filter_by(user_id=target.user_id, price_source=link[0],
                                            external_id=link[1]).first()
        if taken is None:
            target.price_source, target.external_id = link
    db.session.commit()
    return {'prices': prices, 'fill_ups': renamed}
