"""trades

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-15 16:32:43.793857
"""
from collections.abc import Sequence

import geoalchemy2
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0006'
down_revision: str | None = '0005'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Both columns existed before the trades table did; nothing wrote them (the trade
    # endpoints were 501), but the new foreign keys must not meet stray values.
    op.execute("UPDATE items SET active_trade_id = NULL WHERE active_trade_id IS NOT NULL")
    op.execute("DELETE FROM notifications WHERE trade_id IS NOT NULL")
    op.create_table('trades',
    sa.Column('proposer_id', sa.Uuid(), nullable=False),
    sa.Column('recipient_id', sa.Uuid(), nullable=False),
    sa.Column('status', sa.Enum('proposed', 'accepted', 'completed', 'declined', 'withdrawn', 'expired', 'cancelled', name='trade_status'), nullable=False),
    sa.Column('awaiting_user_id', sa.Uuid(), nullable=True),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('closed_by_id', sa.Uuid(), nullable=True),
    sa.Column('closed_reason', sa.Enum('timed_out', 'items_unavailable', 'blocked', name='trade_closed_reason'), nullable=True),
    sa.Column('cancel_reason', sa.Text(), nullable=True),
    sa.Column('cancelled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('accepted_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('proposer_id <> recipient_id', name=op.f('ck_trades_no_self_trade')),
    sa.ForeignKeyConstraint(['awaiting_user_id'], ['users.id'], name=op.f('fk_trades_awaiting_user_id_users'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['closed_by_id'], ['users.id'], name=op.f('fk_trades_closed_by_id_users'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['proposer_id'], ['users.id'], name=op.f('fk_trades_proposer_id_users'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['recipient_id'], ['users.id'], name=op.f('fk_trades_recipient_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_trades'))
    )
    op.create_index('ix_trades_completed', 'trades', ['completed_at', 'id'], unique=False, postgresql_where=sa.text("status = 'completed'"))
    op.create_index('ix_trades_expires_at', 'trades', ['expires_at'], unique=False, postgresql_where=sa.text("status = 'proposed'"))
    op.create_index('ix_trades_proposer_updated', 'trades', ['proposer_id', 'updated_at', 'id'], unique=False)
    op.create_index('ix_trades_recipient_updated', 'trades', ['recipient_id', 'updated_at', 'id'], unique=False)
    op.create_table('trade_confirmations',
    sa.Column('trade_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('photo_key', sa.String(length=512), nullable=False),
    sa.Column('moderation_status', postgresql.ENUM('pending', 'approved', 'rejected', name='moderation_status', create_type=False), nullable=False),
    sa.Column('confirmed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['trade_id'], ['trades.id'], name=op.f('fk_trade_confirmations_trade_id_trades'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_trade_confirmations_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('trade_id', 'user_id', name=op.f('pk_trade_confirmations')),
    sa.UniqueConstraint('photo_key', name=op.f('uq_trade_confirmations_photo_key'))
    )
    op.create_table('trade_ratings',
    sa.Column('trade_id', sa.Uuid(), nullable=False),
    sa.Column('rater_id', sa.Uuid(), nullable=False),
    sa.Column('ratee_id', sa.Uuid(), nullable=False),
    sa.Column('score', sa.SmallInteger(), nullable=False),
    sa.Column('comment', sa.String(length=500), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('score BETWEEN 1 AND 5', name=op.f('ck_trade_ratings_score_range')),
    sa.ForeignKeyConstraint(['ratee_id'], ['users.id'], name=op.f('fk_trade_ratings_ratee_id_users'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['rater_id'], ['users.id'], name=op.f('fk_trade_ratings_rater_id_users'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['trade_id'], ['trades.id'], name=op.f('fk_trade_ratings_trade_id_trades'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('trade_id', 'rater_id', name=op.f('pk_trade_ratings'))
    )
    op.create_index('ix_trade_ratings_ratee', 'trade_ratings', ['ratee_id'], unique=False)
    op.create_table('trade_versions',
    sa.Column('trade_id', sa.Uuid(), nullable=False),
    sa.Column('number', sa.SmallInteger(), nullable=False),
    sa.Column('author_id', sa.Uuid(), nullable=False),
    sa.Column('message', sa.String(length=500), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['author_id'], ['users.id'], name=op.f('fk_trade_versions_author_id_users'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['trade_id'], ['trades.id'], name=op.f('fk_trade_versions_trade_id_trades'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_trade_versions')),
    sa.UniqueConstraint('trade_id', 'number', name=op.f('uq_trade_versions_trade_id'))
    )
    op.create_table('trade_version_items',
    sa.Column('version_id', sa.Uuid(), nullable=False),
    sa.Column('owner_id', sa.Uuid(), nullable=False),
    sa.Column('item_id', sa.Uuid(), nullable=False),
    sa.Column('position', sa.SmallInteger(), nullable=False),
    sa.Column('title', sa.String(length=300), nullable=False),
    sa.Column('condition_grade', postgresql.ENUM('sealed', 'mint', 'near_mint', 'good', 'played', 'loose', 'signed', name='condition_grade', create_type=False), nullable=True),
    sa.Column('estimated_value', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('photo_key', sa.String(length=512), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], name=op.f('fk_trade_version_items_owner_id_users'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['version_id'], ['trade_versions.id'], name=op.f('fk_trade_version_items_version_id_trade_versions'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_trade_version_items')),
    sa.UniqueConstraint('version_id', 'item_id', name=op.f('uq_trade_version_items_version_id'))
    )
    op.create_index('ix_trade_version_items_item', 'trade_version_items', ['item_id'], unique=False)
    op.create_index(op.f('ix_trade_version_items_version_id'), 'trade_version_items', ['version_id'], unique=False)
    op.create_index(op.f('ix_items_active_trade_id'), 'items', ['active_trade_id'], unique=False)
    op.create_foreign_key(op.f('fk_items_active_trade_id_trades'), 'items', 'trades', ['active_trade_id'], ['id'], ondelete='SET NULL')
    op.create_index(op.f('ix_notifications_trade_id'), 'notifications', ['trade_id'], unique=False)
    op.create_foreign_key(op.f('fk_notifications_trade_id_trades'), 'notifications', 'trades', ['trade_id'], ['id'], ondelete='CASCADE')


def downgrade() -> None:
    op.drop_constraint(op.f('fk_notifications_trade_id_trades'), 'notifications', type_='foreignkey')
    op.drop_index(op.f('ix_notifications_trade_id'), table_name='notifications')
    op.drop_constraint(op.f('fk_items_active_trade_id_trades'), 'items', type_='foreignkey')
    op.drop_index(op.f('ix_items_active_trade_id'), table_name='items')
    op.drop_index(op.f('ix_trade_version_items_version_id'), table_name='trade_version_items')
    op.drop_index('ix_trade_version_items_item', table_name='trade_version_items')
    op.drop_table('trade_version_items')
    op.drop_table('trade_versions')
    op.drop_index('ix_trade_ratings_ratee', table_name='trade_ratings')
    op.drop_table('trade_ratings')
    op.drop_table('trade_confirmations')
    op.drop_index('ix_trades_recipient_updated', table_name='trades')
    op.drop_index('ix_trades_proposer_updated', table_name='trades')
    op.drop_index('ix_trades_expires_at', table_name='trades', postgresql_where=sa.text("status = 'proposed'"))
    op.drop_index('ix_trades_completed', table_name='trades', postgresql_where=sa.text("status = 'completed'"))
    op.drop_table('trades')
    op.execute("DROP TYPE trade_closed_reason")
    op.execute("DROP TYPE trade_status")
