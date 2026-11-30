"""NHTSA recalls per vehicle, and the fuel economy alert threshold."""
from alembic import op
import sqlalchemy as sa

revision = 'c4f2a8e1d930'
down_revision = 'b9e1c4d7a2f3'
branch_labels = None
depends_on = None


def upgrade():
    # May's startup schema recovery may already have done some of this.
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())

    if 'vehicle_recalls' not in tables:
        op.create_table(
            'vehicle_recalls',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('vehicle_id', sa.Integer(), sa.ForeignKey('vehicles.id'), nullable=False),
            sa.Column('campaign', sa.String(20), nullable=False),
            sa.Column('component', sa.String(255)),
            sa.Column('summary', sa.Text()),
            sa.Column('consequence', sa.Text()),
            sa.Column('remedy', sa.Text()),
            sa.Column('report_date', sa.Date()),
            sa.Column('park_it', sa.Boolean()),
            sa.Column('park_outside', sa.Boolean()),
            sa.Column('first_seen', sa.DateTime()),
            sa.Column('dismissed', sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column('dismissed_at', sa.DateTime()),
            sa.UniqueConstraint('vehicle_id', 'campaign', name='uq_vehicle_recall_campaign'),
        )
        op.create_index('ix_vehicle_recalls_vehicle_id', 'vehicle_recalls', ['vehicle_id'])

    vehicle_cols = {c['name'] for c in insp.get_columns('vehicles')}
    if 'recalls_checked_at' not in vehicle_cols:
        op.add_column('vehicles', sa.Column('recalls_checked_at', sa.DateTime()))

    user_cols = {c['name'] for c in insp.get_columns('users')}
    if 'economy_alert_threshold' not in user_cols:
        op.add_column('users', sa.Column('economy_alert_threshold', sa.Integer(), nullable=False,
                                         server_default='15'))


def downgrade():
    with op.batch_alter_table('users') as batch:
        batch.drop_column('economy_alert_threshold')
    with op.batch_alter_table('vehicles') as batch:
        batch.drop_column('recalls_checked_at')
    op.drop_index('ix_vehicle_recalls_vehicle_id', table_name='vehicle_recalls')
    op.drop_table('vehicle_recalls')
