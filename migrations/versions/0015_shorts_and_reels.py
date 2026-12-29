"""shorts and reels: a watched video's length (which are Shorts), and the Instagram reel people add to a scout's find

Revision ID: 0015
Revises: 0014
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0015'
down_revision = '0014'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('channel_videos', sa.Column('seconds', sa.Integer(), nullable=True))
    op.add_column('scout_findings', sa.Column('reel_url', sa.String(length=300), nullable=False, server_default=''))


def downgrade() -> None:
    op.drop_column('scout_findings', 'reel_url')
    op.drop_column('channel_videos', 'seconds')
