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
    ExpenseItem,
    ExpenseSource,
    Merchant,
    SenderKind,
    TrackedEmail,
)
from centinel.errors import UserError
from centinel.expenses.schemas import (
    AttachReceiptInput,
    CompareSpendingInput,
    CompareSpendingOut,
    CreateCategoryInput,
    DeleteExpenseInput,
    ExpenseFilters,
    ExpenseOrder,
    ExpenseOut,
    FindMerchantInput,
    FoundItem,
    GetSpendingInput,
    ListExpensesInput,
    MerchantOut,
    MissingField,
    SaveExpenseInput,
    SearchItemsInput,
    SearchItemsOut,
    SetMerchantCategoryInput,
    SetMerchantCategoryOut,
    SpendingChange,
    SpendingGroup,
    SpendingGroupChange,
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


def _set_kind_hint(email: TrackedEmail) -> str:
    return (
        f"The sender {email.sender.email} has no kind yet: ask the user whether it "
        "sends payment notices or store receipts, and set it with set_sender_kind."
    )


def _check_payment_notice(session: Session, gmail_id: str) -> None:
    """Only payment notices create expenses: a store receipt repeats an amount
    that a payment notice already tells, so saving it would count it twice."""
    email = session.scalar(
        select(TrackedEmail).where(TrackedEmail.gmail_id == gmail_id)
    )
    if email is None:
        return
    match email.sender.kind:
        case None:
            raise UserError(_set_kind_hint(email))
        case SenderKind.STORE:
            raise UserError(
                f"The email {gmail_id} is a store receipt, which never creates an "
                "expense. Find the expense of its payment with list_expenses and "
                "use attach_receipt."
            )
        case SenderKind.PAYMENT:
            pass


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
    if data.source_email_id is not None:
        _check_payment_notice(session, data.source_email_id)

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
        spent_at=data.spent_at or datetime.now(UTC),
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
    # Its receipts are read again, to be attached to the right expense.
    session.execute(
        update(TrackedEmail)
        .where(TrackedEmail.expense_id == expense.id)
        .values(status=EmailStatus.PENDING, expense_id=None)
    )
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


def attach_receipt(session: Session, data: AttachReceiptInput) -> ExpenseOut:
    """Complete an expense with what its store receipt tells, and close the receipt."""
    expense = session.get(Expense, data.expense_id)
    if expense is None:
        raise UserError(f"There is no expense with id {data.expense_id}.")
    email = session.scalar(
        select(TrackedEmail).where(TrackedEmail.gmail_id == data.gmail_id)
    )
    if email is None or email.status != EmailStatus.PENDING:
        raise UserError(f"There is no pending email {data.gmail_id}.")
    match email.sender.kind:
        case None:
            raise UserError(_set_kind_hint(email))
        case SenderKind.PAYMENT:
            raise UserError(
                f"The email {data.gmail_id} is a payment notice: save it with "
                "save_expense instead."
            )
        case SenderKind.STORE:
            pass

    if data.merchant is not None:
        merchant = _get_or_create_merchant(session, data.merchant)
        expense.merchant = merchant
        if expense.category is None:
            expense.category = merchant.default_category
    if data.description is not None:
        expense.description = data.description
    if data.items:
        expense.items = [
            ExpenseItem(description=item.description, amount=item.amount)
            for item in data.items
        ]
    email.status = EmailStatus.PROCESSED
    email.expense_id = expense.id
    session.commit()
    return ExpenseOut.from_expense(expense)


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


def _period_totals(
    session: Session,
    data: CompareSpendingInput,
    start_date: date,
    end_date: date,
    group_by: SpendingGroup | None,
) -> dict[tuple[str, str | None], tuple[Decimal, int]]:
    """Total and count of one period, keyed by currency and group label."""
    period = GetSpendingInput(
        **data.model_dump(include=set(ExpenseFilters.model_fields)),
        start_date=start_date,
        end_date=end_date,
    )
    return {
        (currency, _group_label(tuple(key)) if key else None): (total, count)
        for currency, total, count, *key in session.execute(
            _spending_query(session, period, group_by)
        )
    }


def _changes(
    current: dict[tuple[str, str | None], tuple[Decimal, int]],
    previous: dict[tuple[str, str | None], tuple[Decimal, int]],
) -> list[tuple[str | None, SpendingChange]]:
    """Each currency and group of either period, largest change first."""
    zero = (Decimal("0.00"), 0)
    changes = []
    for currency, group in current.keys() | previous.keys():
        total, count = current.get((currency, group), zero)
        previous_total, previous_count = previous.get((currency, group), zero)
        change = total - previous_total
        percent = (
            (change * 100 / previous_total).quantize(Decimal("0.1"))
            if previous_total
            else None
        )
        changes.append(
            (
                group,
                SpendingChange(
                    currency=currency,
                    total=total,
                    count=count,
                    previous_total=previous_total,
                    previous_count=previous_count,
                    change=change,
                    change_percent=percent,
                ),
            )
        )
    changes.sort(key=lambda pair: (pair[1].currency, -abs(pair[1].change)))
    return changes


def compare_spending(
    session: Session, data: CompareSpendingInput
) -> CompareSpendingOut:
    """What was spent in a period against another one, per currency, with the
    change computed here so the agent never subtracts amounts itself."""
    if data.previous_end_date < data.previous_start_date:
        raise UserError(
            f"previous_end_date {data.previous_end_date} is before "
            f"previous_start_date {data.previous_start_date}."
        )

    def compare(
        group_by: SpendingGroup | None,
    ) -> list[tuple[str | None, SpendingChange]]:
        return _changes(
            _period_totals(session, data, data.start_date, data.end_date, group_by),
            _period_totals(
                session,
                data,
                data.previous_start_date,
                data.previous_end_date,
                group_by,
            ),
        )

    totals = [change for _, change in compare(None)]
    if data.group_by is None:
        return CompareSpendingOut(totals=totals)
    groups = [
        SpendingGroupChange(group=group, **change.model_dump())
        for group, change in compare(SpendingGroup(data.group_by.value))
    ]
    return CompareSpendingOut(totals=totals, groups=groups)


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
    if data.amount is not None:
        stmt = stmt.where(Expense.amount == data.amount)
    if data.order_by == ExpenseOrder.AMOUNT:
        stmt = stmt.order_by(Expense.amount.desc())
    stmt = stmt.order_by(Expense.spent_at.desc()).limit(data.limit)
    return [ExpenseOut.from_expense(expense) for expense in session.scalars(stmt)]


def search_items(session: Session, data: SearchItemsInput) -> SearchItemsOut:
    """Items whose description contains the query, and what they cost in total."""
    matching = _filter_expenses(
        session,
        select(ExpenseItem, Expense)
        .join(Expense)
        .where(ExpenseItem.description.ilike(f"%{data.query.strip()}%")),
        data,
        data.start_date,
        data.end_date,
    )
    found = session.execute(
        matching.order_by(Expense.spent_at.desc(), ExpenseItem.id).limit(data.limit)
    )
    items = [
        FoundItem(
            description=item.description,
            amount=item.amount,
            expense_id=expense.id,
            spent_at=expense.spent_at,
            merchant=expense.merchant.name if expense.merchant else None,
            currency=expense.currency,
        )
        for item, expense in found
    ]
    totals_query = (
        matching.with_only_columns(
            Expense.currency, func.sum(ExpenseItem.amount), func.count()
        )
        .where(ExpenseItem.amount.is_not(None))
        .group_by(Expense.currency)
        .order_by(Expense.currency)
    )
    totals = [
        SpendingTotal(currency=currency, total=total, count=count)
        for currency, total, count in session.execute(totals_query)
        # Never None: only items with a price are summed.
        if total is not None
    ]
    return SearchItemsOut(items=items, totals=totals)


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
