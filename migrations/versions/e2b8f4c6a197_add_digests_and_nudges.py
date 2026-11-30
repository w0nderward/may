"""Monthly summary, price and service-forecast alert prefs; fill-up nudges."""
from alembic import op
import sqlalchemy as sa

revision = 'e2b8f4c6a197'
down_revision = 'd7a3e9b2c514'
branch_labels = None
depends_on = None


def upgrade():
    insp = sa.inspect(op.get_bind())
    users = {c['name'] for c in insp.get_columns('users')}
    for name in ('monthly_summary', 'price_alerts', 'service_forecast_alerts'):
        if name not in users:
            op.add_column('users', sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.true()))
    if 'fillup_nudge_at' not in users:
        op.add_column('users', sa.Column('fillup_nudge_at', sa.DateTime()))
    schedules = {c['name'] for c in insp.get_columns('maintenance_schedules')}
    if 'forecast_notified_key' not in schedules:
        op.add_column('maintenance_schedules', sa.Column('forecast_notified_key', sa.String(64)))


def downgrade():
    with op.batch_alter_table('maintenance_schedules') as batch:
        batch.drop_column('forecast_notified_key')
    with op.batch_alter_table('users') as batch:
        for name in ('fillup_nudge_at', 'service_forecast_alerts', 'price_alerts', 'monthly_summary'):
            batch.drop_column(name)
