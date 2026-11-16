"""initial schema

Revision ID: 0001
Revises: 
Create Date: 2026-10-27 17:20:15.842003
"""
from collections.abc import Sequence

import geoalchemy2
import sqlalchemy as sa
from alembic import op
from geoalchemy2 import Geography
from sqlalchemy.dialects import postgresql

revision: str = '0001'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


ENUM_TYPES = (
    "catalog_source",
    "moderation_status",
    "collection_visibility",
    "collection_item_kind",
    "oauth_provider",
    "condition_grade",
)


def upgrade() -> None:
    # postgis: users.location / meetup spots; pg_trgm: fuzzy catalog search + wishlist
    # matching; unaccent: accent-insensitive search.
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute("CREATE EXTENSION IF NOT EXISTS unaccent")

    op.create_table('catalog_items',
    sa.Column('source', sa.Enum('igdb', 'bricklink', 'tcg', 'upc', 'manual', name='catalog_source'), nullable=False),
    sa.Column('external_id', sa.String(length=255), nullable=False),
    sa.Column('name', sa.String(length=500), nullable=False),
    sa.Column('image_url', sa.String(length=2048), nullable=True),
    sa.Column('estimated_value', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('metadata_json', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('cached_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_catalog_items')),
    sa.UniqueConstraint('source', 'external_id', name=op.f('uq_catalog_items_source'))
    )
    op.create_index('ix_catalog_items_name_trgm', 'catalog_items', ['name'], unique=False, postgresql_using='gin', postgresql_ops={'name': 'gin_trgm_ops'})
    op.create_geospatial_table('users',
    sa.Column('email', sa.String(length=320), nullable=False),
    sa.Column('password_hash', sa.String(length=255), nullable=True),
    sa.Column('display_name', sa.String(length=50), nullable=False),
    sa.Column('bio', sa.Text(), nullable=True),
    sa.Column('avatar_key', sa.String(length=512), nullable=True),
    sa.Column('avatar_moderation_status', sa.Enum('pending', 'approved', 'rejected', name='moderation_status'), nullable=True),
    sa.Column('trust_score', sa.Float(), nullable=True),
    sa.Column('location', Geography(geometry_type='POINT', srid=4326, dimension=2, spatial_index=False, from_text='ST_GeogFromText', name='geography'), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_users'))
    )
    op.create_geospatial_index('idx_users_location', 'users', ['location'], unique=False, postgresql_using='gist', postgresql_ops={})
    op.create_index('uq_users_email_lower', 'users', [sa.literal_column('lower(email)')], unique=True)
    op.create_table('catalog_barcodes',
    sa.Column('barcode', sa.String(length=14), nullable=False),
    sa.Column('catalog_item_id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['catalog_item_id'], ['catalog_items.id'], name=op.f('fk_catalog_barcodes_catalog_item_id_catalog_items'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('barcode', name=op.f('pk_catalog_barcodes'))
    )
    op.create_index(op.f('ix_catalog_barcodes_catalog_item_id'), 'catalog_barcodes', ['catalog_item_id'], unique=False)
    op.create_table('collections',
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=80), nullable=False),
    sa.Column('visibility', sa.Enum('public', 'private', name='collection_visibility'), nullable=False),
    sa.Column('is_tradeable', sa.Boolean(), nullable=False),
    sa.Column('item_kind', sa.Enum('physical', 'digital', name='collection_item_kind'), nullable=False),
    sa.Column('layout_json', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("NOT (visibility = 'private' AND is_tradeable)", name=op.f('ck_collections_private_not_tradeable')),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_collections_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_collections'))
    )
    op.create_index(op.f('ix_collections_user_id'), 'collections', ['user_id'], unique=False)
    op.create_index('uq_collections_user_name_lower', 'collections', ['user_id', sa.literal_column('lower(name)')], unique=True)
    op.create_table('refresh_tokens',
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('token_hash', sa.String(length=64), nullable=False),
    sa.Column('family_id', sa.Uuid(), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_refresh_tokens_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_refresh_tokens')),
    sa.UniqueConstraint('token_hash', name=op.f('uq_refresh_tokens_token_hash'))
    )
    op.create_index(op.f('ix_refresh_tokens_family_id'), 'refresh_tokens', ['family_id'], unique=False)
    op.create_index(op.f('ix_refresh_tokens_user_id'), 'refresh_tokens', ['user_id'], unique=False)
    op.create_table('user_identities',
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('provider', sa.Enum('google', 'apple', name='oauth_provider'), nullable=False),
    sa.Column('subject', sa.String(length=255), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_user_identities_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_user_identities')),
    sa.UniqueConstraint('provider', 'subject', name=op.f('uq_user_identities_provider'))
    )
    op.create_index(op.f('ix_user_identities_user_id'), 'user_identities', ['user_id'], unique=False)
    op.create_table('items',
    sa.Column('collection_id', sa.Uuid(), nullable=False),
    sa.Column('catalog_item_id', sa.Uuid(), nullable=True),
    sa.Column('title', sa.String(length=300), nullable=False),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('condition_grade', sa.Enum('sealed', 'mint', 'near_mint', 'good', 'played', 'loose', 'signed', name='condition_grade'), nullable=True),
    sa.Column('estimated_value', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('is_open_to_trade', sa.Boolean(), nullable=False),
    sa.Column('active_trade_id', sa.Uuid(), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['catalog_item_id'], ['catalog_items.id'], name=op.f('fk_items_catalog_item_id_catalog_items'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['collection_id'], ['collections.id'], name=op.f('fk_items_collection_id_collections'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_items'))
    )
    op.create_index(op.f('ix_items_catalog_item_id'), 'items', ['catalog_item_id'], unique=False)
    op.create_index(op.f('ix_items_collection_id'), 'items', ['collection_id'], unique=False)
    op.create_index('ix_items_open_to_trade', 'items', ['collection_id'], unique=False, postgresql_where=sa.text('is_open_to_trade'))
    op.create_index('ix_items_search_tsv', 'items', [sa.literal_column("to_tsvector('simple', coalesce(title, '') || ' ' || coalesce(notes, ''))")], unique=False, postgresql_using='gin')
    op.create_index('ix_items_title_trgm', 'items', ['title'], unique=False, postgresql_using='gin', postgresql_ops={'title': 'gin_trgm_ops'})
    op.create_table('tag_categories',
    sa.Column('collection_id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=40), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['collection_id'], ['collections.id'], name=op.f('fk_tag_categories_collection_id_collections'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_tag_categories'))
    )
    op.create_index(op.f('ix_tag_categories_collection_id'), 'tag_categories', ['collection_id'], unique=False)
    op.create_index('uq_tag_categories_collection_name_lower', 'tag_categories', ['collection_id', sa.literal_column('lower(name)')], unique=True)
    op.create_table('item_photos',
    sa.Column('item_id', sa.Uuid(), nullable=False),
    sa.Column('s3_key', sa.String(length=512), nullable=False),
    sa.Column('moderation_status', postgresql.ENUM('pending', 'approved', 'rejected', name='moderation_status', create_type=False), nullable=False),
    sa.Column('is_ownership_proof', sa.Boolean(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['item_id'], ['items.id'], name=op.f('fk_item_photos_item_id_items'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_item_photos')),
    sa.UniqueConstraint('s3_key', name=op.f('uq_item_photos_s3_key'))
    )
    op.create_index(op.f('ix_item_photos_item_id'), 'item_photos', ['item_id'], unique=False)
    op.create_table('tag_values',
    sa.Column('category_id', sa.Uuid(), nullable=False),
    sa.Column('label', sa.String(length=60), nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['category_id'], ['tag_categories.id'], name=op.f('fk_tag_values_category_id_tag_categories'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_tag_values'))
    )
    op.create_index(op.f('ix_tag_values_category_id'), 'tag_values', ['category_id'], unique=False)
    op.create_index('uq_tag_values_category_label_lower', 'tag_values', ['category_id', sa.literal_column('lower(label)')], unique=True)
    op.create_table('item_tags',
    sa.Column('item_id', sa.Uuid(), nullable=False),
    sa.Column('category_id', sa.Uuid(), nullable=False),
    sa.Column('value_id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['category_id'], ['tag_categories.id'], name=op.f('fk_item_tags_category_id_tag_categories'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['item_id'], ['items.id'], name=op.f('fk_item_tags_item_id_items'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['value_id'], ['tag_values.id'], name=op.f('fk_item_tags_value_id_tag_values'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('item_id', 'category_id', name=op.f('pk_item_tags'))
    )
    op.create_index(op.f('ix_item_tags_value_id'), 'item_tags', ['value_id'], unique=False)
    # ### end Alembic commands ###


def downgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    op.drop_index(op.f('ix_item_tags_value_id'), table_name='item_tags')
    op.drop_table('item_tags')
    op.drop_index('uq_tag_values_category_label_lower', table_name='tag_values')
    op.drop_index(op.f('ix_tag_values_category_id'), table_name='tag_values')
    op.drop_table('tag_values')
    op.drop_index(op.f('ix_item_photos_item_id'), table_name='item_photos')
    op.drop_table('item_photos')
    op.drop_index('uq_tag_categories_collection_name_lower', table_name='tag_categories')
    op.drop_index(op.f('ix_tag_categories_collection_id'), table_name='tag_categories')
    op.drop_table('tag_categories')
    op.drop_index('ix_items_title_trgm', table_name='items', postgresql_using='gin', postgresql_ops={'title': 'gin_trgm_ops'})
    op.drop_index('ix_items_search_tsv', table_name='items', postgresql_using='gin')
    op.drop_index('ix_items_open_to_trade', table_name='items', postgresql_where=sa.text('is_open_to_trade'))
    op.drop_index(op.f('ix_items_collection_id'), table_name='items')
    op.drop_index(op.f('ix_items_catalog_item_id'), table_name='items')
    op.drop_table('items')
    op.drop_index(op.f('ix_user_identities_user_id'), table_name='user_identities')
    op.drop_table('user_identities')
    op.drop_index(op.f('ix_refresh_tokens_user_id'), table_name='refresh_tokens')
    op.drop_index(op.f('ix_refresh_tokens_family_id'), table_name='refresh_tokens')
    op.drop_table('refresh_tokens')
    op.drop_index('uq_collections_user_name_lower', table_name='collections')
    op.drop_index(op.f('ix_collections_user_id'), table_name='collections')
    op.drop_table('collections')
    op.drop_index(op.f('ix_catalog_barcodes_catalog_item_id'), table_name='catalog_barcodes')
    op.drop_table('catalog_barcodes')
    op.drop_index('uq_users_email_lower', table_name='users')
    op.drop_geospatial_index('idx_users_location', table_name='users', postgresql_using='gist', column_name='location')
    op.drop_geospatial_table('users')
    op.drop_index('ix_catalog_items_name_trgm', table_name='catalog_items', postgresql_using='gin', postgresql_ops={'name': 'gin_trgm_ops'})
    op.drop_table('catalog_items')
    for name in ENUM_TYPES:
        op.execute(f"DROP TYPE IF EXISTS {name}")
    # ### end Alembic commands ###
