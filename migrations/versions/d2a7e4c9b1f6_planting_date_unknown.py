"""A planting record may have no date.

Revision ID: d2a7e4c9b1f6
Revises: c6f1b8d3e9a4
Create Date: 2026-12-03

A contract with no date used to get the day of the import as its planting
date. reforestation_record.date_planted is now nullable, and
date_planted_unknown says the source gave none.

No existing row changes: rows imported earlier keep the date they have.
"""

import sqlalchemy as sa
from alembic import op

revision = 'd2a7e4c9b1f6'
down_revision = 'c6f1b8d3e9a4'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('reforestation_record', sa.Column(
        'date_planted_unknown', sa.Boolean(), nullable=False,
        server_default=sa.false()))
    op.alter_column('reforestation_record', 'date_planted',
                    existing_type=sa.Date(), nullable=True)


def downgrade():
    # The older schema needs a date. The site's own date is the closest
    # thing there is; before this migration it was the import day.
    op.execute("UPDATE reforestation_record r "
               "SET date_planted = s.date_established FROM site s "
               "WHERE s.site_id = r.site_id AND r.date_planted IS NULL")
    op.alter_column('reforestation_record', 'date_planted',
                    existing_type=sa.Date(), nullable=False)
    op.drop_column('reforestation_record', 'date_planted_unknown')
