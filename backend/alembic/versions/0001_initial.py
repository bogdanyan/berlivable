"""initial schema

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-25

"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
import geoalchemy2
from geoalchemy2 import Geometry
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '0001_initial'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # env.py does this too; here it also covers offline `--sql` output.
    op.execute('CREATE EXTENSION IF NOT EXISTS postgis')
    op.create_table('clusters',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(), nullable=False),
    sa.Column('timezone', sa.String(), server_default=sa.text("'Europe/Berlin'"), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('min_lon', sa.Float(), nullable=True),
    sa.Column('min_lat', sa.Float(), nullable=True),
    sa.Column('max_lon', sa.Float(), nullable=True),
    sa.Column('max_lat', sa.Float(), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('name')
    )
    op.create_table('tags',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(), nullable=False),
    sa.Column('display_name', sa.String(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('name')
    )
    op.create_table('users',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('email', sa.String(), nullable=False),
    sa.Column('username', sa.String(), nullable=False),
    sa.Column('name', sa.String(), nullable=True),
    sa.Column('surname', sa.String(), nullable=True),
    sa.Column('password_hash', sa.String(), nullable=True),
    sa.Column('role', sa.Enum('USER', 'MODERATOR', 'ADMIN', name='user_role'), server_default='USER', nullable=False),
    sa.Column('token_version', sa.Integer(), server_default=sa.text('1'), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('created_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('email'),
    sa.UniqueConstraint('username', name='uq_users_username')
    )
    op.create_table('import_runs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('source', sa.String(), nullable=False),
    sa.Column('status', sa.Enum('RUNNING', 'PLANNED', 'APPLYING', 'DONE', 'FAILED', 'CANCELLED', name='import_run_status'), server_default='RUNNING', nullable=False),
    sa.Column('cluster_id', sa.Integer(), nullable=True),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('counts', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('feed', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('started_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.Column('planned_at', sa.DateTime(), nullable=True),
    sa.Column('heartbeat_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.Column('finished_at', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['cluster_id'], ['clusters.id'], ),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_import_runs_source_started', 'import_runs', ['source', 'started_at'], unique=False)
    op.create_index('uq_import_runs_in_flight', 'import_runs', ['source'], unique=True, postgresql_where=sa.text("status IN ('RUNNING', 'PLANNED', 'APPLYING')"))
    op.create_geospatial_table('utility_points',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('address', sa.String(), nullable=True),
    sa.Column('geom', Geometry(geometry_type='POINT', srid=4326, dimension=2, spatial_index=False, from_text='ST_GeomFromEWKT', name='geometry', nullable=False), nullable=False),
    sa.Column('cluster_id', sa.Integer(), nullable=False),
    sa.Column('fees_desc', sa.Text(), nullable=True),
    sa.Column('season_start_month', sa.SmallInteger(), nullable=True),
    sa.Column('season_end_month', sa.SmallInteger(), nullable=True),
    sa.Column('is_accessible', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('is_pet_allowed', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('is_owner_verified', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('like_count', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('dislike_count', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.Column('last_confirmed_at', sa.DateTime(), nullable=True),
    sa.CheckConstraint('(season_start_month IS NULL AND season_end_month IS NULL) OR (season_start_month BETWEEN 1 AND 12 AND season_end_month BETWEEN 1 AND 12)', name='ck_utility_points_season_months'),
    sa.ForeignKeyConstraint(['cluster_id'], ['clusters.id'], ),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_geospatial_index('idx_utility_points_geom', 'utility_points', ['geom'], unique=False, postgresql_using='gist', postgresql_ops={})
    op.create_table('import_run_items',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('run_id', sa.Integer(), nullable=False),
    sa.Column('action', sa.String(), nullable=False),
    sa.Column('status', sa.Enum('PLANNED', 'APPLIED', 'SKIPPED', 'STALE', 'FAILED', name='import_item_status'), server_default='PLANNED', nullable=False),
    sa.Column('decision', sa.Enum('APPROVED', 'REJECTED', name='import_item_decision'), nullable=True),
    sa.Column('decided_by', sa.Integer(), nullable=True),
    sa.Column('decided_at', sa.DateTime(), nullable=True),
    sa.Column('decision_point_id', sa.Integer(), nullable=True),
    sa.Column('natural_key', sa.String(), nullable=False),
    sa.Column('target_point_id', sa.Integer(), nullable=True),
    sa.Column('ledger_id', sa.Integer(), nullable=True),
    sa.Column('item', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('error', sa.Text(), nullable=True),
    sa.ForeignKeyConstraint(['decided_by'], ['users.id'], ),
    sa.ForeignKeyConstraint(['decision_point_id'], ['utility_points.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['run_id'], ['import_runs.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['target_point_id'], ['utility_points.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_import_run_items_run_action', 'import_run_items', ['run_id', 'action'], unique=False)
    op.create_index('ix_import_run_items_run_status', 'import_run_items', ['run_id', 'status'], unique=False)
    op.create_table('operating_hours',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('utility_point_id', sa.Integer(), nullable=False),
    sa.Column('day_of_week', sa.Integer(), nullable=False),
    sa.Column('is_24h', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('open_time', sa.Time(), nullable=False),
    sa.Column('close_time', sa.Time(), nullable=False),
    sa.ForeignKeyConstraint(['utility_point_id'], ['utility_points.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_operating_hours_point_day', 'operating_hours', ['utility_point_id', 'day_of_week'], unique=False)
    op.create_table('user_votes',
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('utility_point_id', sa.Integer(), nullable=False),
    sa.Column('vote_type', sa.Enum('LIKE', 'DISLIKE', name='vote_type'), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['utility_point_id'], ['utility_points.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('user_id', 'utility_point_id')
    )
    op.create_index('ix_user_votes_point', 'user_votes', ['utility_point_id'], unique=False)
    op.create_table('utility_point_images',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('utility_point_id', sa.Integer(), nullable=False),
    sa.Column('s3_key', sa.String(), nullable=False),
    sa.Column('uploaded_by', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['uploaded_by'], ['users.id'], ),
    sa.ForeignKeyConstraint(['utility_point_id'], ['utility_points.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('utility_point_sources',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('utility_point_id', sa.Integer(), nullable=False),
    sa.Column('source', sa.String(), nullable=False),
    sa.Column('external_id', sa.String(), nullable=True),
    sa.Column('natural_key', sa.String(), nullable=False),
    sa.Column('content_hash', sa.String(), nullable=False),
    sa.Column('snapshot', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('first_seen_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.Column('last_seen_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['utility_point_id'], ['utility_points.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('utility_point_id', 'source', name='uq_point_sources_point_source')
    )
    op.create_index('ix_point_sources_natural_key', 'utility_point_sources', ['source', 'natural_key'], unique=False)
    op.create_index('uq_point_sources_external_id', 'utility_point_sources', ['source', 'external_id'], unique=True, postgresql_where=sa.text('external_id IS NOT NULL'))
    op.create_table('utility_point_suggestions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('suggestion_type', sa.Enum('CREATE_POINT', 'EDIT_POINT', 'DELETE_POINT', name='suggestion_type'), nullable=False),
    sa.Column('target_point_id', sa.Integer(), nullable=True),
    sa.Column('suggested_data', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('status', sa.Enum('PENDING', 'APPROVED', 'REJECTED', name='suggestion_status'), server_default='PENDING', nullable=False),
    sa.Column('proof_of_ownership_s3_key', sa.String(), nullable=True),
    sa.Column('submitter_reason', sa.String(), nullable=True),
    sa.Column('reviewed_by', sa.Integer(), nullable=True),
    sa.Column('resolution_reason', sa.String(), nullable=True),
    sa.Column('created_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
    sa.Column('resolved_at', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['reviewed_by'], ['users.id'], ),
    sa.ForeignKeyConstraint(['target_point_id'], ['utility_points.id'], ),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_suggestions_user_target_status', 'utility_point_suggestions', ['user_id', 'target_point_id', 'status'], unique=False)
    op.create_table('utility_point_tags',
    sa.Column('utility_point_id', sa.Integer(), nullable=False),
    sa.Column('tag_id', sa.Integer(), nullable=False),
    sa.Column('description', sa.String(), nullable=True),
    sa.ForeignKeyConstraint(['tag_id'], ['tags.id'], ),
    sa.ForeignKeyConstraint(['utility_point_id'], ['utility_points.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('utility_point_id', 'tag_id')
    )


def downgrade() -> None:
    op.drop_table('utility_point_tags')
    op.drop_index('ix_suggestions_user_target_status', table_name='utility_point_suggestions')
    op.drop_table('utility_point_suggestions')
    op.drop_index('uq_point_sources_external_id', table_name='utility_point_sources', postgresql_where=sa.text('external_id IS NOT NULL'))
    op.drop_index('ix_point_sources_natural_key', table_name='utility_point_sources')
    op.drop_table('utility_point_sources')
    op.drop_table('utility_point_images')
    op.drop_index('ix_user_votes_point', table_name='user_votes')
    op.drop_table('user_votes')
    op.drop_index('ix_operating_hours_point_day', table_name='operating_hours')
    op.drop_table('operating_hours')
    op.drop_index('ix_import_run_items_run_status', table_name='import_run_items')
    op.drop_index('ix_import_run_items_run_action', table_name='import_run_items')
    op.drop_table('import_run_items')
    op.drop_geospatial_index('idx_utility_points_geom', table_name='utility_points', postgresql_using='gist', column_name='geom')
    op.drop_geospatial_table('utility_points')
    op.drop_index('uq_import_runs_in_flight', table_name='import_runs', postgresql_where=sa.text("status IN ('RUNNING', 'PLANNED', 'APPLYING')"))
    op.drop_index('ix_import_runs_source_started', table_name='import_runs')
    op.drop_table('import_runs')
    op.drop_table('users')
    op.drop_table('tags')
    op.drop_table('clusters')
    # Dropping a table leaves its enum types behind, and the next upgrade would fail on them.
    # PostGIS stays installed: other objects may depend on it.
    for enum_name in (
        'import_item_decision', 'import_item_status', 'import_run_status',
        'suggestion_type', 'suggestion_status', 'vote_type', 'user_role',
    ):
        op.execute(f'DROP TYPE IF EXISTS {enum_name}')
