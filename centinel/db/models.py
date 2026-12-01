from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    MetaData,
    Numeric,
    String,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# Deterministic constraint names so Alembic migrations are reproducible.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class PaymentMethod(StrEnum):
    DIGITAL_WALLET = "digital_wallet"
    DEBIT_CARD = "debit_card"
    CREDIT_CARD = "credit_card"
    CASH = "cash"
    TRANSFER = "transfer"
    OTHER = "other"


class ExpenseSource(StrEnum):
    EMAIL = "email"
    MANUAL = "manual"


class SenderKind(StrEnum):
    # Notices of money leaving the user's accounts: banks, cards, digital wallets.
    PAYMENT = "payment"
    # Order receipts: they tell what was bought, never that money left.
    STORE = "store"


class EmailStatus(StrEnum):
    PENDING = "pending"
    PROCESSED = "processed"
    IGNORED = "ignored"


def _str_enum(enum_cls: type[StrEnum], name: str) -> Enum:
    # Stored as VARCHAR + CHECK instead of a native Postgres ENUM,
    # so adding a value later is a simple migration.
    return Enum(
        enum_cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=20,
        values_callable=lambda e: [member.value for member in e],
    )


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50), unique=True)


class Merchant(Base):
    """A store or person the agent already knows, with the category it learned."""

    __tablename__ = "merchants"
    __table_args__ = (
        # Two people can share a masked name like "Edilberto Mac*"; the visible
        # digits of their number tell them apart. Without digits, names stay
        # unique: NULLS NOT DISTINCT makes two NULL references collide.
        UniqueConstraint("name", "reference", postgresql_nulls_not_distinct=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    reference: Mapped[str | None] = mapped_column(String(20))
    default_category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))

    default_category: Mapped[Category | None] = relationship()


class Expense(Base):
    __tablename__ = "expenses"
    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint(
            "(source = 'email') = (source_email_id IS NOT NULL)",
            name="email_source_has_email_id",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3))
    spent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    description: Mapped[str | None] = mapped_column(String(500))
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))
    merchant_id: Mapped[int | None] = mapped_column(ForeignKey("merchants.id"))
    payment_method: Mapped[PaymentMethod] = mapped_column(
        _str_enum(PaymentMethod, "payment_method")
    )
    source: Mapped[ExpenseSource] = mapped_column(_str_enum(ExpenseSource, "source"))
    # Gmail message id; unique so the same email can never create two expenses.
    source_email_id: Mapped[str | None] = mapped_column(String(100), unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    category: Mapped[Category | None] = relationship()
    merchant: Mapped[Merchant | None] = relationship()
    items: Mapped[list[ExpenseItem]] = relationship(
        order_by="ExpenseItem.id", cascade="all, delete-orphan"
    )


class ExpenseItem(Base):
    """One line of a store receipt: what was bought within an expense."""

    __tablename__ = "expense_items"
    __table_args__ = (CheckConstraint("amount > 0", name="amount_positive"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    expense_id: Mapped[int] = mapped_column(
        ForeignKey("expenses.id", ondelete="CASCADE"), index=True
    )
    description: Mapped[str] = mapped_column(String(300))
    # In the expense's currency. Null when the receipt gives no price per line.
    amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))


class TrackedSender(Base):
    """An email address whose emails Centinel reads to find expenses."""

    __tablename__ = "tracked_senders"

    id: Mapped[int] = mapped_column(primary_key=True)
    # 320 is the longest valid email address.
    email: Mapped[str] = mapped_column(String(320), unique=True)
    # Null for senders added before kinds existed: the agent asks the user.
    kind: Mapped[SenderKind | None] = mapped_column(_str_enum(SenderKind, "kind"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class TrackedEmail(Base):
    """An email Centinel already saw. Only its id is kept, never its content."""

    __tablename__ = "tracked_emails"

    id: Mapped[int] = mapped_column(primary_key=True)
    gmail_id: Mapped[str] = mapped_column(String(100), unique=True)
    # Removing a sender forgets its emails; the expenses they created stay.
    sender_id: Mapped[int] = mapped_column(
        ForeignKey("tracked_senders.id", ondelete="CASCADE")
    )
    status: Mapped[EmailStatus] = mapped_column(
        _str_enum(EmailStatus, "status"), default=EmailStatus.PENDING
    )
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # The expense a store receipt completes. Payment notices are linked the
    # other way, by Expense.source_email_id.
    expense_id: Mapped[int | None] = mapped_column(
        ForeignKey("expenses.id", ondelete="SET NULL")
    )
    # Whether its long lines were counted in its sender's template, so an
    # email read again is not counted twice.
    template_counted: Mapped[bool] = mapped_column(
        default=False, server_default=false()
    )

    sender: Mapped[TrackedSender] = relationship()


class TemplateLine(Base):
    """A long line of a sender's emails, kept only as its hash.

    Lines that come again in every email of a sender, like legal notices, are
    left out of what the agent reads. See centinel/emails/templates.py.
    """

    __tablename__ = "template_lines"
    __table_args__ = (UniqueConstraint("sender_id", "line_hash"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # Removing a sender forgets its template.
    sender_id: Mapped[int] = mapped_column(
        ForeignKey("tracked_senders.id", ondelete="CASCADE")
    )
    # SHA-256 in hex of the line, taken after personal data was hidden.
    line_hash: Mapped[str] = mapped_column(String(64))
    emails_seen: Mapped[int] = mapped_column(default=1)
