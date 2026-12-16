"""analysis group overrides: remember which teams' groups were corrected by hand

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-16 12:00:00

Adds a table; existing tables aren't altered. Corrections made before this weren't
recorded, so teams in live data sets that have a group but aren't on the watchlist or
the district schools list are taken to be corrections and kept.
"""
from alembic import op
import sqlalchemy as sa


revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('analysis_group_overrides',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('round_id', sa.Integer(), nullable=False),
    sa.Column('team_number', sa.String(length=32), nullable=False),
    sa.ForeignKeyConstraint(['round_id'], ['analysis_rounds.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('round_id', 'team_number', name='uq_analysis_group_override')
    )
    op.execute("""
        INSERT INTO analysis_group_overrides (round_id, team_number)
        SELECT DISTINCT t.round_id, t.team_number
        FROM analysis_teams t JOIN analysis_rounds r ON r.id = t.round_id
        WHERE r.source = 'live' AND t.grp <> ''
          AND t.team_number NOT IN (SELECT team_number FROM watch_teams)
          AND t.team_number NOT IN (SELECT team_number FROM team_aliases)""")


def downgrade() -> None:
    op.drop_table('analysis_group_overrides')
