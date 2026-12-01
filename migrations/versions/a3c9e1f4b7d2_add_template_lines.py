"""add template lines

Revision ID: a3c9e1f4b7d2
Revises: 72811a688dc4
Create Date: 2026-12-01 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a3c9e1f4b7d2'
down_revision: Union[str, Sequence[str], None] = '72811a688dc4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('template_lines',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('sender_id', sa.Integer(), nullable=False),
    sa.Column('line_hash', sa.String(length=64), nullable=False),
    sa.Column('emails_seen', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['sender_id'], ['tracked_senders.id'], name=op.f('fk_template_lines_sender_id_tracked_senders'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_template_lines')),
    sa.UniqueConstraint('sender_id', 'line_hash', name=op.f('uq_template_lines_sender_id'))
    )
    # Emails read before templates existed count as not counted: the next
    # reading of a pending one counts it.
    op.add_column('tracked_emails', sa.Column('template_counted', sa.Boolean(), server_default=sa.false(), nullable=False))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('tracked_emails', 'template_counted')
    op.drop_table('template_lines')
