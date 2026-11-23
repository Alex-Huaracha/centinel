"""add sender kinds, receipts and expense items

Revision ID: 72811a688dc4
Revises: c75f5fe629e8
Create Date: 2026-11-23 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '72811a688dc4'
down_revision: Union[str, Sequence[str], None] = 'c75f5fe629e8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # Senders tracked so far get no kind: the agent asks the user for each one,
    # so no address is written in this public repository.
    op.add_column('tracked_senders', sa.Column('kind', sa.Enum('payment', 'store', name='kind', native_enum=False, create_constraint=True, length=20), nullable=True))
    op.add_column('tracked_emails', sa.Column('expense_id', sa.Integer(), nullable=True))
    op.create_foreign_key(op.f('fk_tracked_emails_expense_id_expenses'), 'tracked_emails', 'expenses', ['expense_id'], ['id'], ondelete='SET NULL')
    op.create_table('expense_items',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('expense_id', sa.Integer(), nullable=False),
    sa.Column('description', sa.String(length=300), nullable=False),
    sa.Column('amount', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.CheckConstraint('amount > 0', name=op.f('ck_expense_items_amount_positive')),
    sa.ForeignKeyConstraint(['expense_id'], ['expenses.id'], name=op.f('fk_expense_items_expense_id_expenses'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_expense_items'))
    )
    op.create_index(op.f('ix_expense_items_expense_id'), 'expense_items', ['expense_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_expense_items_expense_id'), table_name='expense_items')
    op.drop_table('expense_items')
    op.drop_constraint(op.f('fk_tracked_emails_expense_id_expenses'), 'tracked_emails', type_='foreignkey')
    op.drop_column('tracked_emails', 'expense_id')
    op.drop_column('tracked_senders', 'kind')
