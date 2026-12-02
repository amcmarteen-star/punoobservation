"""Applications to register, or take over, an organization.

Revision ID: c6f1b8d3e9a4
Revises: b8d3f5a1c7e4
Create Date: 2026-12-02

Adds two tables (organization_registration and its documents) and
notification.registration_id, nullable. No existing row changes.
"""

import sqlalchemy as sa
from alembic import op

revision = 'c6f1b8d3e9a4'
down_revision = 'b8d3f5a1c7e4'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'organization_registration',
        sa.Column('registration_id', sa.Integer(), primary_key=True),
        sa.Column('applicant_id', sa.Integer(),
                  sa.ForeignKey('users.user_id'), nullable=False),
        sa.Column('organization_name', sa.String(150), nullable=False),
        sa.Column('organization_type', sa.String(100), nullable=False),
        sa.Column('municipality', sa.String(100), nullable=False),
        sa.Column('cenro', sa.String(100), nullable=False),
        sa.Column('contact_name', sa.String(120), nullable=False),
        sa.Column('contact_number', sa.String(11), nullable=False),
        sa.Column('contact_email', sa.String(120), nullable=True),
        sa.Column('proof_type', sa.String(30), nullable=False),
        sa.Column('proof_other', sa.String(100), nullable=True),
        sa.Column('claimed_organization_id', sa.Integer(),
                  sa.ForeignKey('organization.organization_id'),
                  nullable=True),
        sa.Column('status', sa.String(20), nullable=False,
                  server_default='Pending'),
        sa.Column('review_note', sa.Text(), nullable=True),
        sa.Column('reviewed_by', sa.Integer(),
                  sa.ForeignKey('users.user_id'), nullable=True),
        sa.Column('reviewed_at', sa.DateTime(), nullable=True),
        sa.Column('submitted_at', sa.DateTime(), nullable=False),
        sa.Column('resubmitted_at', sa.DateTime(), nullable=True),
        sa.Column('organization_id', sa.Integer(),
                  sa.ForeignKey('organization.organization_id'),
                  nullable=True),
    )
    op.create_index('ix_org_registration_cenro_status',
                    'organization_registration', ['cenro', 'status'])
    # one open application per person
    open_rows = sa.text("status IN ('Pending', 'Returned')")
    op.create_index('uq_org_registration_open_applicant',
                    'organization_registration', ['applicant_id'],
                    unique=True, postgresql_where=open_rows,
                    sqlite_where=open_rows)

    op.create_table(
        'organization_registration_document',
        sa.Column('document_id', sa.Integer(), primary_key=True),
        sa.Column('registration_id', sa.Integer(),
                  sa.ForeignKey('organization_registration.registration_id'),
                  nullable=False),
        sa.Column('file_url', sa.String(255), nullable=False),
        sa.Column('original_name', sa.String(255), nullable=True),
        sa.Column('file_hash', sa.String(64), nullable=True),
        sa.Column('mime_type', sa.String(60), nullable=True),
        sa.Column('uploaded_at', sa.DateTime(), nullable=False),
    )

    op.add_column('notification', sa.Column(
        'registration_id', sa.Integer(), nullable=True))
    op.create_foreign_key(
        'fk_notification_registration_id', 'notification',
        'organization_registration', ['registration_id'],
        ['registration_id'])


def downgrade():
    op.drop_constraint('fk_notification_registration_id', 'notification',
                       type_='foreignkey')
    op.drop_column('notification', 'registration_id')
    op.drop_table('organization_registration_document')
    op.drop_table('organization_registration')
