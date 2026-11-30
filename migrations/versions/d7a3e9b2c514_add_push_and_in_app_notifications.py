"""Web Push subscriptions and the in-app notification inbox."""
from alembic import op
import sqlalchemy as sa

revision = 'd7a3e9b2c514'
down_revision = 'c4f2a8e1d930'
branch_labels = None
depends_on = None


def upgrade():
    # May's startup create_all() may already have made these tables.
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if 'push_subscriptions' not in tables:
        op.create_table(
            'push_subscriptions',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
            sa.Column('endpoint', sa.String(1000), nullable=False, unique=True),
            sa.Column('p256dh', sa.String(255), nullable=False),
            sa.Column('auth', sa.String(255), nullable=False),
            sa.Column('device', sa.String(255)),
            sa.Column('created_at', sa.DateTime()),
            sa.Column('last_used_at', sa.DateTime()),
        )
        op.create_index('ix_push_subscriptions_user_id', 'push_subscriptions', ['user_id'])
    if 'in_app_notifications' not in tables:
        op.create_table(
            'in_app_notifications',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
            sa.Column('title', sa.String(255), nullable=False),
            sa.Column('message', sa.Text()),
            sa.Column('url', sa.String(500)),
            sa.Column('created_at', sa.DateTime()),
            sa.Column('read_at', sa.DateTime()),
        )
        op.create_index('ix_in_app_notifications_user_id', 'in_app_notifications', ['user_id'])
        op.create_index('ix_in_app_notifications_created_at', 'in_app_notifications', ['created_at'])


def downgrade():
    op.drop_table('in_app_notifications')
    op.drop_table('push_subscriptions')
