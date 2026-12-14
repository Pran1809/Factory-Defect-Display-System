"""Rejection Hub: TAFE Channel sync, field locks, complaint history, process documents and AI root-cause drafts.

ADDITIVE and data-preserving:
  * complaints: source (default 'manual'), notification_no (unique), notification_type, tips_level, tafe_status,
    tafe_values, locked_fields, tafe_conflicts, tafe_synced_at. Every existing complaint becomes source 'manual'
    and keeps all its values.
  * new tables tafe_notifications, sync_runs, history_complaints, process_documents, root_cause_drafts

Revision ID: 0009
Revises: 0008
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None

LONGTEXT = sa.Text().with_variant(mysql.MEDIUMTEXT(), 'mysql')
TABLE_ARGS = dict(mysql_charset='utf8mb4', mysql_collate='utf8mb4_unicode_ci', mysql_engine='InnoDB')


def _stamps():
    return [sa.Column('created_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
            sa.Column('updated_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False)]


def upgrade():
    op.add_column('complaints', sa.Column('source', sa.String(16), nullable=False, server_default='manual'))
    op.add_column('complaints', sa.Column('notification_no', sa.String(20), nullable=True))
    op.add_column('complaints', sa.Column('notification_type', sa.String(8), nullable=True))
    op.add_column('complaints', sa.Column('tips_level', sa.String(4), nullable=True))
    op.add_column('complaints', sa.Column('tafe_status', sa.String(80), nullable=True))
    op.add_column('complaints', sa.Column('tafe_values', LONGTEXT, nullable=True))
    op.add_column('complaints', sa.Column('locked_fields', sa.Text(), nullable=True))
    op.add_column('complaints', sa.Column('tafe_conflicts', LONGTEXT, nullable=True))
    op.add_column('complaints', sa.Column('tafe_synced_at', sa.DateTime(), nullable=True))
    op.create_unique_constraint('uq_complaints_notification_no', 'complaints', ['notification_no'])

    op.create_table(
        'tafe_notifications',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('notification_no', sa.String(20), nullable=False),
        sa.Column('tips_level', sa.String(4)),
        sa.Column('notification_type', sa.String(8)),
        sa.Column('rejection_type', sa.String(80)),
        sa.Column('notification_date', sa.Date()),
        sa.Column('part_number', sa.String(100)),
        sa.Column('part_desc', sa.String(300)),
        sa.Column('plant', sa.String(20)),
        sa.Column('qty', sa.Integer()),
        sa.Column('uom', sa.String(10)),
        sa.Column('lot_no', sa.String(60)),
        sa.Column('status', sa.String(80)),
        sa.Column('priority_type', sa.String(60)),
        sa.Column('defect_texts', LONGTEXT),
        sa.Column('detail', LONGTEXT),
        sa.Column('resp_days', sa.Text()),
        sa.Column('details_fetched_at', sa.DateTime()),
        sa.Column('details_error', sa.String(300)),
        sa.Column('last_seen_at', sa.DateTime()),
        sa.Column('complaint_id', sa.Integer()),
        *_stamps(),
        sa.ForeignKeyConstraint(['complaint_id'], ['complaints.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('notification_no'),
        **TABLE_ARGS,
    )
    op.create_index('ix_tafe_notif_part', 'tafe_notifications', ['part_number'])
    op.create_index('ix_tafe_notif_date', 'tafe_notifications', ['notification_date'])

    op.create_table(
        'sync_runs',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('run_key', sa.String(60), nullable=False),
        sa.Column('trigger', sa.String(16), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('tries', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('date_from', sa.Date(), nullable=False),
        sa.Column('date_to', sa.Date(), nullable=False),
        sa.Column('plants', sa.String(200), nullable=False),
        sa.Column('progress', LONGTEXT),
        sa.Column('stats', sa.Text()),
        sa.Column('log', LONGTEXT),
        sa.Column('error', sa.String(500)),
        sa.Column('started_by_id', sa.Integer()),
        sa.Column('started_at', sa.DateTime(), nullable=False),
        sa.Column('heartbeat_at', sa.DateTime(), nullable=False),
        sa.Column('finished_at', sa.DateTime()),
        sa.ForeignKeyConstraint(['started_by_id'], ['administrators.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('run_key'),
        **TABLE_ARGS,
    )
    op.create_index('ix_sync_runs_started', 'sync_runs', ['started_at'])

    op.create_table(
        'history_complaints',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('row_key', sa.String(64), nullable=False),
        sa.Column('notification_no', sa.String(20)),
        sa.Column('complaint_date', sa.Date()),
        sa.Column('part_number', sa.String(100)),
        sa.Column('part_desc', sa.String(300)),
        sa.Column('qty', sa.Integer()),
        sa.Column('plant', sa.String(20)),
        sa.Column('nonconformance', sa.Text()),
        sa.Column('category_raw', sa.String(120)),
        sa.Column('category', sa.String(120)),
        sa.Column('disposition', sa.String(200)),
        sa.Column('remarks', sa.String(300)),
        sa.Column('source_file', sa.String(255)),
        sa.Column('imported_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('row_key'),
        **TABLE_ARGS,
    )
    op.create_index('ix_history_part', 'history_complaints', ['part_number'])
    op.create_index('ix_history_date', 'history_complaints', ['complaint_date'])

    op.create_table(
        'process_documents',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('doc_type', sa.String(20), nullable=False),
        sa.Column('part_number', sa.String(100)),
        sa.Column('part_name', sa.String(200)),
        sa.Column('applies_to', sa.String(500), nullable=False),
        sa.Column('doc_no', sa.String(100)),
        sa.Column('title', sa.String(255), nullable=False),
        sa.Column('original_filename', sa.String(255), nullable=False),
        sa.Column('rows', LONGTEXT, nullable=False),
        sa.Column('uploaded_by_id', sa.Integer()),
        sa.Column('uploaded_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['uploaded_by_id'], ['administrators.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        **TABLE_ARGS,
    )

    op.create_table(
        'root_cause_drafts',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('complaint_id', sa.Integer(), nullable=False),
        sa.Column('part_id', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(16), nullable=False, server_default='draft'),
        sa.Column('content', LONGTEXT, nullable=False),
        sa.Column('evidence', LONGTEXT),
        sa.Column('model_name', sa.String(100)),
        sa.Column('created_by_id', sa.Integer()),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('reviewed_by_id', sa.Integer()),
        sa.Column('reviewed_at', sa.DateTime()),
        sa.ForeignKeyConstraint(['complaint_id'], ['complaints.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['part_id'], ['defective_parts.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by_id'], ['administrators.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['reviewed_by_id'], ['administrators.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        **TABLE_ARGS,
    )
    op.create_index('ix_rca_part', 'root_cause_drafts', ['part_id', 'id'])


def downgrade():
    for t in ('root_cause_drafts', 'process_documents', 'history_complaints', 'sync_runs', 'tafe_notifications'):
        op.drop_table(t)
    op.drop_constraint('uq_complaints_notification_no', 'complaints', type_='unique')
    for c in ('tafe_synced_at', 'tafe_conflicts', 'locked_fields', 'tafe_values', 'tafe_status', 'tips_level',
              'notification_type', 'notification_no', 'source'):
        op.drop_column('complaints', c)
