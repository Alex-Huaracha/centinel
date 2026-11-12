"""Business logic for expenses, merchants and categories.

Each function receives a database session and a schema input, commits its own
changes and returns a schema output. The agent tools and the HTTP endpoints
are thin adapters over these functions.
"""

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import (
    ColumnElement,
    Date,
    Select,
    cast,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.orm import QueryableAttribute, Session

from centinel.config import get_settings
from centinel.db.models import (
    Category,
    EmailStatus,
    Expense,
    ExpenseSource,
    Merchant,
    TrackedEmail,
)
from centinel.errors import UserError
from centinel.expenses.schemas import (
    CreateCategoryInput,
    DeleteExpenseInput,
    ExpenseFilters,
    ExpenseOrder,
    ExpenseOut,
    FindMerchantInput,
    GetSpendingInput,
    ListExpensesInput,
    MerchantOut,
    MissingField,
    SaveExpenseInput,
    SetMerchantCategoryInput,
    SetMerchantCategoryOut,
    SpendingGroup,
    SpendingGroupTotal,
    SpendingOut,
    SpendingTotal,
    UpdateExpenseInput,
)

# --- Helpers ---


def _find_category(session: Session, name: str) -> Category | None:
    return session.scalar(
        select(Category).where(func.lower(Category.name) == name.strip().lower())
    )


def _get_category(session: Session, name: str) -> Category:
    category = _find_category(session, name)
    if category is None:
        raise UserError(
            f"Unknown category '{name}'. "
            f"Valid categories: {', '.join(list_categories(session))}."
        )
    return category


def _find_merchant_exact(
    session: Session, name: str, reference: str | None
) -> Merchant | None:
    return session.scalar(
        select(Merchant).where(
            func.lower(Merchant.name) == name.strip().lower(),
            Merchant.reference.is_not_distinct_from(reference),
        )
    )


def _get_or_create_merchant(
    session: Session, name: str, reference: str | None = None
) -> Merchant:
    merchant = _find_merchant_exact(session, name, reference)
    if merchant is None:
        merchant = Merchant(name=name.strip(), reference=reference)
        session.add(merchant)
    return merchant


def _usual_currency(session: Session) -> str:
    """The currency of most of the user's expenses, for amounts given without one."""
    currency = session.scalar(
        select(Expense.currency)
        .group_by(Expense.currency)
        .order_by(func.count().desc(), Expense.currency)
        .limit(1)
    )
    if currency is None:
        raise UserError(
            "There are no expenses yet to take the currency from: ask the user "
            "which currency this amount is in."
        )
    return currency


# A store's later emails (ready for pickup, delivered) can arrive days after the
# purchase, and the bank notice may carry another date than the store's.
DUPLICATE_WINDOW = timedelta(days=3)


def _possible_duplicates(
    session: Session, amount: Decimal, currency: str, spent_at: datetime
) -> list[Expense]:
    """Expenses of the same amount close in time. The merchant is not compared:
    the store and the bank name the same purchase differently."""
    return list(
        session.scalars(
            select(Expense)
            .where(
                Expense.amount == amount,
                Expense.currency == currency,
                Expense.spent_at.between(
                    spent_at - DUPLICATE_WINDOW, spent_at + DUPLICATE_WINDOW
                ),
            )
            .order_by(Expense.spent_at)
        )
    )


def _describe(expense: Expense) -> str:
    merchant = f" at {expense.merchant.name}" if expense.merchant else ""
    day = expense.spent_at.astimezone(get_settings().timezone).date()
    return f"#{expense.id} ({expense.currency} {expense.amount}{merchant} on {day})"


def _start_of_day(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=get_settings().timezone)


def _filter_expenses(
    session: Session,
    stmt: Select,
    filters: ExpenseFilters,
    start_date: date | None,
    end_date: date | None,
) -> Select:
    """Filter by whole days in the user's timezone, both ends inclusive."""
    if start_date is not None and end_date is not None and end_date < start_date:
        raise UserError(f"end_date {end_date} is before start_date {start_date}.")
    if start_date is not None:
        stmt = stmt.where(Expense.spent_at >= _start_of_day(start_date))
    if end_date is not None:
        # Up to the start of the next day, so the whole end_date is included.
        stmt = stmt.where(
            Expense.spent_at < _start_of_day(end_date + timedelta(days=1))
        )
    if filters.category:
        category = _get_category(session, filters.category)
        stmt = stmt.where(Expense.category_id == category.id)
    if filters.merchant:
        # A subquery rather than a join, so the caller can still join merchants.
        stmt = stmt.where(
            Expense.merchant_id.in_(
                select(Merchant.id).where(
                    Merchant.name.ilike(f"%{filters.merchant.strip()}%")
                )
            )
        )
    if filters.payment_method is not None:
        stmt = stmt.where(Expense.payment_method == filters.payment_method)
    return stmt


def _local_period(unit: SpendingGroup) -> ColumnElement[date]:
    """First day of the expense's day, week or month, in the user's timezone."""
    local_time = func.timezone(get_settings().timezone.key, Expense.spent_at)
    return cast(func.date_trunc(unit.value, local_time), Date).label("period")


def _group_label(key: tuple) -> str | None:
    match key:
        case (date() as day,):
            return day.isoformat()
        case (name, reference) if reference is not None:
            return f"{name} ({reference})"
        case (name, *_):
            return name
        case _:
            return None


# --- Service ---


def save_expense(session: Session, data: SaveExpenseInput) -> ExpenseOut:
    """Register a new expense."""
    if data.source_email_id is not None and session.scalar(
        select(Expense.id).where(Expense.source_email_id == data.source_email_id)
    ):
        raise UserError(f"The email {data.source_email_id} was already registered.")
    currency = data.currency or _usual_currency(session)
    spent_at = data.spent_at or datetime.now(UTC)

    # Only emails are checked: one purchase sends several of them, while two
    # equal expenses the user tells in chat are two real ones.
    if data.source_email_id is not None and not data.not_duplicate:
        duplicates = _possible_duplicates(session, data.amount, currency, spent_at)
        if duplicates:
            raise UserError(
                "Not saved: possible duplicate of "
                f"{', '.join(_describe(expense) for expense in duplicates)}. If the "
                "email is an order status update, close it with ignore_email. If it "
                "is the same purchase, add what it tells with update_expense and "
                "close it with ignore_email. Only if it clearly is a different "
                "purchase, call save_expense again with not_duplicate set to true."
            )

    merchant = (
        _get_or_create_merchant(session, data.merchant, data.merchant_reference)
        if data.merchant
        else None
    )
    if data.category is not None:
        category = _get_category(session, data.category)
        # The first category a merchant gets is learned for its future expenses.
        if merchant is not None and merchant.default_category is None:
            merchant.default_category = category
    else:
        category = merchant.default_category if merchant else None

    expense = Expense(
        amount=data.amount,
        currency=currency,
        spent_at=spent_at,
        description=data.description,
        merchant=merchant,
        category=category,
        payment_method=data.payment_method,
        source=ExpenseSource.EMAIL if data.source_email_id else ExpenseSource.MANUAL,
        source_email_id=data.source_email_id,
    )
    session.add(expense)
    if data.source_email_id is not None:
        session.execute(
            update(TrackedEmail)
            .where(TrackedEmail.gmail_id == data.source_email_id)
            .values(status=EmailStatus.PROCESSED)
        )
    session.commit()
    return ExpenseOut.from_expense(expense)


def update_expense(session: Session, data: UpdateExpenseInput) -> ExpenseOut:
    """Change the given fields of one expense."""
    expense = session.get(Expense, data.id)
    if expense is None:
        raise UserError(f"There is no expense with id {data.id}.")

    if data.merchant is not None:
        expense.merchant = _get_or_create_merchant(
            session, data.merchant, data.merchant_reference
        )
    if data.category is not None:
        expense.category = _get_category(session, data.category)
    for field in ("amount", "currency", "spent_at", "description", "payment_method"):
        value = getattr(data, field)
        if value is not None:
            setattr(expense, field, value)
    session.commit()
    return ExpenseOut.from_expense(expense)


def delete_expense(session: Session, data: DeleteExpenseInput) -> ExpenseOut:
    """Delete one expense and return it as it was."""
    expense = session.get(Expense, data.id)
    if expense is None:
        raise UserError(f"There is no expense with id {data.id}.")
    deleted = ExpenseOut.from_expense(expense)
    if expense.source_email_id is not None:
        # Its email was not an expense after all, and must not be read again.
        session.execute(
            update(TrackedEmail)
            .where(TrackedEmail.gmail_id == expense.source_email_id)
            .values(status=EmailStatus.IGNORED)
        )
    session.delete(expense)
    session.commit()
    return deleted


def _spending_query(
    session: Session, data: GetSpendingInput, group_by: SpendingGroup | None
) -> Select:
    """Sum and count of the filtered expenses per currency and group_by key."""
    total = func.sum(Expense.amount)
    stmt = select(Expense.currency, total, func.count())
    keys: list[QueryableAttribute | ColumnElement]
    match group_by:
        case None:
            keys = []
        case SpendingGroup.CATEGORY:
            keys = [Category.name]
            stmt = stmt.outerjoin(Expense.category)
        case SpendingGroup.MERCHANT:
            keys = [Merchant.name, Merchant.reference]
            stmt = stmt.outerjoin(Expense.merchant)
        case SpendingGroup.DAY | SpendingGroup.WEEK | SpendingGroup.MONTH:
            keys = [_local_period(group_by)]
    # Categories and merchants largest first; periods in date order.
    by_total = group_by in (SpendingGroup.CATEGORY, SpendingGroup.MERCHANT)
    stmt = (
        stmt.add_columns(*keys)
        .group_by(Expense.currency, *keys)
        .order_by(Expense.currency, *([total.desc()] if by_total else keys))
    )
    return _filter_expenses(session, stmt, data, data.start_date, data.end_date)


def get_spending(session: Session, data: GetSpendingInput) -> SpendingOut:
    """Total spent in a period, one row per currency (amounts are never mixed),
    plus a breakdown by category, merchant or period when group_by is given."""
    totals = [
        SpendingTotal(currency=currency, total=total, count=count)
        for currency, total, count in session.execute(
            _spending_query(session, data, None)
        )
    ]
    if data.group_by is None:
        return SpendingOut(totals=totals)
    groups = [
        SpendingGroupTotal(
            group=_group_label(tuple(key)), currency=currency, total=total, count=count
        )
        for currency, total, count, *key in session.execute(
            _spending_query(session, data, data.group_by)
        )
    ]
    return SpendingOut(totals=totals, groups=groups)


def list_expenses(session: Session, data: ListExpensesInput) -> list[ExpenseOut]:
    """List expenses, most recent or largest first."""
    stmt = _filter_expenses(
        session, select(Expense), data, data.start_date, data.end_date
    )
    match data.missing:
        case None:
            pass
        case MissingField.CATEGORY:
            stmt = stmt.where(Expense.category_id.is_(None))
        case MissingField.DESCRIPTION:
            stmt = stmt.where(
                or_(Expense.description.is_(None), Expense.description == "")
            )
    if data.order_by == ExpenseOrder.AMOUNT:
        stmt = stmt.order_by(Expense.amount.desc())
    stmt = stmt.order_by(Expense.spent_at.desc()).limit(data.limit)
    return [ExpenseOut.from_expense(expense) for expense in session.scalars(stmt)]


def find_merchant(session: Session, data: FindMerchantInput) -> list[MerchantOut]:
    """Look up known merchants whose name contains the query."""
    stmt = (
        select(Merchant)
        .where(Merchant.name.ilike(f"%{data.query.strip()}%"))
        .order_by(Merchant.name)
        .limit(10)
    )
    return [MerchantOut.from_merchant(merchant) for merchant in session.scalars(stmt)]


def set_merchant_category(
    session: Session, data: SetMerchantCategoryInput
) -> SetMerchantCategoryOut:
    """Learn a merchant's category and apply it to its uncategorized expenses."""
    category = _get_category(session, data.category)
    merchant = _get_or_create_merchant(session, data.merchant, data.merchant_reference)
    merchant.default_category = category
    session.flush()

    updated_ids = session.scalars(
        update(Expense)
        .where(Expense.merchant_id == merchant.id, Expense.category_id.is_(None))
        .values(category_id=category.id)
        .returning(Expense.id)
    ).all()
    session.commit()
    return SetMerchantCategoryOut(
        merchant=MerchantOut.from_merchant(merchant), expenses_updated=len(updated_ids)
    )


def list_categories(session: Session) -> list[str]:
    """Names of all categories, alphabetically."""
    return list(session.scalars(select(Category.name).order_by(Category.name)))


def create_category(session: Session, data: CreateCategoryInput) -> str:
    """Add a new category and return its name, stored in lowercase."""
    name = data.name.lower()
    if _find_category(session, name) is not None:
        raise UserError(f"The category '{name}' already exists.")
    session.add(Category(name=name))
    session.commit()
    return name
