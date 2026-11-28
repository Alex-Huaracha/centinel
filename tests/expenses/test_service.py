from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from centinel.config import get_settings
from centinel.db.models import (
    EmailStatus,
    Expense,
    ExpenseItem,
    ExpenseSource,
    PaymentMethod,
    SenderKind,
    TrackedEmail,
    TrackedSender,
)
from centinel.errors import UserError
from centinel.expenses.schemas import (
    AttachReceiptInput,
    CompareSpendingInput,
    ComparisonGroup,
    CreateCategoryInput,
    DeleteExpenseInput,
    ExpenseOrder,
    FindMerchantInput,
    GetSpendingInput,
    ItemInput,
    ListExpensesInput,
    MissingField,
    SaveExpenseInput,
    SearchItemsInput,
    SetMerchantCategoryInput,
    SpendingGroup,
    UpdateExpenseInput,
)
from centinel.expenses.service import (
    attach_receipt,
    compare_spending,
    create_category,
    delete_expense,
    find_merchant,
    get_spending,
    list_categories,
    list_expenses,
    save_expense,
    search_items,
    set_merchant_category,
    update_expense,
)

# Days are counted in the user's timezone.
TZ = get_settings().timezone
OCT_1 = datetime(2026, 10, 1, tzinfo=TZ)
OCT_15 = datetime(2026, 10, 15, tzinfo=TZ)
OCT_31_NIGHT = datetime(2026, 10, 31, 23, 30, tzinfo=TZ)
NOV_1 = datetime(2026, 11, 1, tzinfo=TZ)
OCTOBER = {"start_date": date(2026, 10, 1), "end_date": date(2026, 10, 31)}


def _save(session: Session, **fields) -> int:
    return save_expense(session, SaveExpenseInput(**{"currency": "PEN", **fields})).id


def _email(session: Session, gmail_id: str, kind: SenderKind | None) -> TrackedEmail:
    """A pending email from a sender of this kind."""
    email = TrackedEmail(
        gmail_id=gmail_id,
        sender=TrackedSender(email=f"{gmail_id}@example.com", kind=kind),
        received_at=NOV_1,
    )
    session.add(email)
    session.commit()
    return email


# --- save_expense ---


def test_save_expense_creates_merchant_and_category(session: Session):
    result = save_expense(
        session,
        SaveExpenseInput(
            currency="PEN", amount=Decimal("25.50"), merchant="Tambo", category="Food"
        ),
    )

    assert result.amount == Decimal("25.50")
    assert result.currency == "PEN"
    assert result.merchant == "Tambo"
    assert result.category == "food"


def test_save_expense_without_currency_takes_the_most_used_one(session: Session):
    _save(session, amount=Decimal(1), currency="USD")
    _save(session, amount=Decimal(2), currency="MXN")
    _save(session, amount=Decimal(3), currency="MXN")

    result = save_expense(session, SaveExpenseInput(amount=Decimal(4)))

    assert result.currency == "MXN"


def test_save_expense_without_currency_or_expenses_asks_for_it(session: Session):
    with pytest.raises(UserError, match="ask the user which currency"):
        save_expense(session, SaveExpenseInput(amount=Decimal(4), merchant="Tambo"))

    assert find_merchant(session, FindMerchantInput(query="Tambo")) == []


def test_save_expense_uses_learned_merchant_category(session: Session):
    set_merchant_category(
        session, SetMerchantCategoryInput(merchant="Tambo", category="food")
    )

    result = save_expense(
        session, SaveExpenseInput(currency="PEN", amount=Decimal(10), merchant="TAMBO")
    )

    assert result.merchant == "Tambo"
    assert result.category == "food"


def test_save_expense_teaches_category_to_new_merchant(session: Session):
    _save(session, amount=Decimal(25), merchant="Bembos", category="food")

    result = save_expense(
        session, SaveExpenseInput(currency="PEN", amount=Decimal(22), merchant="Bembos")
    )

    assert result.category == "food"


def test_save_expense_keeps_merchant_learned_category(session: Session):
    _save(session, amount=Decimal(25), merchant="Tambo", category="food")
    _save(session, amount=Decimal(5), merchant="Tambo", category="transport")

    result = save_expense(
        session, SaveExpenseInput(currency="PEN", amount=Decimal(1), merchant="Tambo")
    )

    assert result.category == "food"


def test_save_expense_rejects_unknown_category(session: Session):
    with pytest.raises(UserError, match="Valid categories: food, shopping, transport"):
        save_expense(
            session,
            SaveExpenseInput(currency="PEN", amount=Decimal(10), category="pets"),
        )


def test_save_expense_rejects_duplicate_email(session: Session):
    _save(session, amount=Decimal(10), source_email_id="gmail-123")

    with pytest.raises(UserError, match="already registered"):
        _save(session, amount=Decimal(10), source_email_id="gmail-123")


def test_save_expense_from_a_payment_notice_closes_it(session: Session):
    email = _email(session, "g-1", SenderKind.PAYMENT)

    _save(session, amount=Decimal(10), source_email_id="g-1")

    assert email.status == EmailStatus.PROCESSED


def test_save_expense_refuses_a_store_receipt(session: Session):
    _email(session, "g-1", SenderKind.STORE)

    with pytest.raises(UserError, match="store receipt.*attach_receipt"):
        _save(session, amount=Decimal(10), source_email_id="g-1")
    assert list_expenses(session, ListExpensesInput()) == []


def test_save_expense_asks_for_the_kind_of_a_sender_without_one(session: Session):
    _email(session, "g-1", None)

    with pytest.raises(UserError, match="g-1@example.com has no kind.*set_sender_kind"):
        _save(session, amount=Decimal(10), source_email_id="g-1")


def test_save_expense_sets_source_from_email_id(session: Session):
    email = save_expense(
        session,
        SaveExpenseInput(currency="PEN", amount=Decimal(10), source_email_id="g-1"),
    )
    manual = save_expense(session, SaveExpenseInput(currency="PEN", amount=Decimal(10)))

    assert session.get_one(Expense, email.id).source == ExpenseSource.EMAIL
    assert session.get_one(Expense, manual.id).source == ExpenseSource.MANUAL


@pytest.mark.parametrize(
    "fields",
    [
        {"amount": Decimal(0)},
        {"amount": Decimal("1.234")},
        {"amount": Decimal(10), "currency": "soles"},
    ],
    ids=["zero-amount", "three-decimals", "bad-currency"],
)
def test_save_expense_input_validation(fields: dict):
    with pytest.raises(ValidationError):
        SaveExpenseInput(**fields)


def test_datetime_without_offset_is_in_user_timezone():
    data = SaveExpenseInput.model_validate(
        {"amount": 1, "spent_at": "2026-10-01T12:00:00"}
    )

    assert data.spent_at == datetime(2026, 10, 1, 12, tzinfo=TZ)


def test_datetime_with_offset_is_kept():
    data = SaveExpenseInput.model_validate(
        {"amount": 1, "spent_at": "2026-10-01T12:00:00+00:00"}
    )

    assert data.spent_at == datetime(2026, 10, 1, 12, tzinfo=UTC)
    assert data.spent_at is not None and data.spent_at.utcoffset() == timedelta(0)


# --- get_spending ---


def test_get_spending_sums_per_currency_within_period(session: Session):
    _save(session, amount=Decimal("10.10"), spent_at=OCT_1, category="food")
    _save(session, amount=Decimal("5.20"), spent_at=OCT_15, category="transport")
    _save(session, amount=Decimal(30), currency="USD", spent_at=OCT_15)
    _save(session, amount=Decimal(1), spent_at=OCT_31_NIGHT)  # end_date is inclusive
    _save(session, amount=Decimal(99), spent_at=NOV_1)

    totals = get_spending(session, GetSpendingInput(**OCTOBER)).totals

    assert [(t.currency, t.total, t.count) for t in totals] == [
        ("PEN", Decimal("16.30"), 3),
        ("USD", Decimal("30.00"), 1),
    ]


def test_get_spending_single_day_includes_the_whole_day(session: Session):
    _save(session, amount=Decimal(7), spent_at=OCT_31_NIGHT)

    day = date(2026, 10, 31)
    totals = get_spending(
        session, GetSpendingInput(start_date=day, end_date=day)
    ).totals

    assert [(t.total, t.count) for t in totals] == [(Decimal("7.00"), 1)]


def test_get_spending_rejects_end_before_start(session: Session):
    with pytest.raises(UserError, match="is before start_date"):
        get_spending(
            session,
            GetSpendingInput(start_date=date(2026, 10, 31), end_date=date(2026, 10, 1)),
        )


def test_get_spending_filters_by_category(session: Session):
    _save(session, amount=Decimal(10), spent_at=OCT_1, category="food")
    _save(session, amount=Decimal(5), spent_at=OCT_1, category="transport")

    totals = get_spending(session, GetSpendingInput(**OCTOBER, category="food")).totals

    assert [(t.total, t.count) for t in totals] == [(Decimal("10.00"), 1)]


def test_get_spending_returns_empty_lists_without_expenses(session: Session):
    result = get_spending(session, GetSpendingInput(**OCTOBER))

    assert result.totals == []
    assert result.groups == []


def test_get_spending_filters_by_merchant_and_payment_method(session: Session):
    card = PaymentMethod.DEBIT_CARD
    _save(
        session,
        amount=Decimal(10),
        spent_at=OCT_1,
        merchant="Wong",
        payment_method=card,
    )
    _save(session, amount=Decimal(4), spent_at=OCT_1, merchant="Wong")
    _save(
        session,
        amount=Decimal(7),
        spent_at=OCT_1,
        merchant="Tambo",
        payment_method=card,
    )

    by_merchant = get_spending(
        session, GetSpendingInput(**OCTOBER, merchant="won")
    ).totals
    by_both = get_spending(
        session, GetSpendingInput(**OCTOBER, merchant="won", payment_method=card)
    ).totals

    assert [(t.total, t.count) for t in by_merchant] == [(Decimal("14.00"), 2)]
    assert [(t.total, t.count) for t in by_both] == [(Decimal("10.00"), 1)]


def test_get_spending_by_category_largest_first(session: Session):
    _save(session, amount=Decimal(10), spent_at=OCT_1, category="food")
    _save(session, amount=Decimal(5), spent_at=OCT_15, category="food")
    _save(session, amount=Decimal(30), spent_at=OCT_15, category="transport")
    _save(session, amount=Decimal(2), spent_at=OCT_15)

    result = get_spending(
        session, GetSpendingInput(**OCTOBER, group_by=SpendingGroup.CATEGORY)
    )

    assert [(t.group, t.total, t.count) for t in result.groups] == [
        ("transport", Decimal("30.00"), 1),
        ("food", Decimal("15.00"), 2),
        (None, Decimal("2.00"), 1),
    ]
    # The whole period comes summed too, so the agent never adds up the groups.
    assert [(t.total, t.count) for t in result.totals] == [(Decimal("47.00"), 4)]


def test_get_spending_by_merchant_tells_apart_references(session: Session):
    _save(session, amount=Decimal(20), spent_at=OCT_1, merchant="Wong")
    _save(
        session,
        amount=Decimal(10),
        spent_at=OCT_1,
        merchant="Ana Ro*",
        merchant_reference="606",
    )
    _save(
        session,
        amount=Decimal(5),
        spent_at=OCT_1,
        merchant="Ana Ro*",
        merchant_reference="478",
    )

    totals = get_spending(
        session, GetSpendingInput(**OCTOBER, group_by=SpendingGroup.MERCHANT)
    ).groups

    assert [t.group for t in totals] == ["Wong", "Ana Ro* (606)", "Ana Ro* (478)"]


def test_get_spending_by_month_uses_the_user_timezone(session: Session):
    _save(session, amount=Decimal(1), spent_at=OCT_1)
    _save(session, amount=Decimal(2), spent_at=OCT_31_NIGHT)  # already November in UTC
    _save(session, amount=Decimal(4), spent_at=NOV_1)

    totals = get_spending(
        session,
        GetSpendingInput(
            start_date=date(2026, 10, 1),
            end_date=date(2026, 11, 30),
            group_by=SpendingGroup.MONTH,
        ),
    ).groups

    assert [(t.group, t.total) for t in totals] == [
        ("2026-10-01", Decimal("3.00")),
        ("2026-11-01", Decimal("4.00")),
    ]


def test_get_spending_by_week_starts_on_monday(session: Session):
    _save(session, amount=Decimal(1), spent_at=OCT_1)  # Thursday
    _save(session, amount=Decimal(2), spent_at=OCT_15)  # Thursday, two weeks later

    totals = get_spending(
        session, GetSpendingInput(**OCTOBER, group_by=SpendingGroup.WEEK)
    ).groups

    assert [t.group for t in totals] == ["2026-09-28", "2026-10-12"]


# --- compare_spending ---

OCTOBER_VS_SEPTEMBER = {
    **OCTOBER,
    "previous_start_date": date(2026, 9, 1),
    "previous_end_date": date(2026, 9, 30),
}
SEP_10 = datetime(2026, 9, 10, tzinfo=TZ)


def test_compare_spending_computes_the_change_per_currency(session: Session):
    _save(session, amount=Decimal(80), spent_at=SEP_10)
    _save(session, amount=Decimal(100), spent_at=OCT_1)
    _save(session, amount=Decimal(20), currency="USD", spent_at=OCT_15)
    _save(session, amount=Decimal(99), spent_at=NOV_1)  # in neither period

    totals = compare_spending(
        session, CompareSpendingInput(**OCTOBER_VS_SEPTEMBER)
    ).totals

    assert [
        (t.currency, t.total, t.previous_total, t.change, t.change_percent)
        for t in totals
    ] == [
        ("PEN", Decimal("100.00"), Decimal("80.00"), Decimal("20.00"), Decimal("25.0")),
        # Nothing to compare with: no percentage.
        ("USD", Decimal("20.00"), Decimal("0.00"), Decimal("20.00"), None),
    ]


def test_compare_spending_by_category_largest_change_first(session: Session):
    _save(session, amount=Decimal(50), spent_at=SEP_10, category="food")
    _save(session, amount=Decimal(60), spent_at=OCT_1, category="food")
    _save(session, amount=Decimal(40), spent_at=SEP_10, category="transport")
    _save(session, amount=Decimal(30), spent_at=OCT_1, category="shopping")

    groups = compare_spending(
        session,
        CompareSpendingInput(**OCTOBER_VS_SEPTEMBER, group_by=ComparisonGroup.CATEGORY),
    ).groups

    assert [(g.group, g.change, g.change_percent) for g in groups] == [
        # A category of only one period still shows up.
        ("transport", Decimal("-40.00"), Decimal("-100.0")),
        ("shopping", Decimal("30.00"), None),
        ("food", Decimal("10.00"), Decimal("20.0")),
    ]


def test_compare_spending_rejects_previous_end_before_start(session: Session):
    with pytest.raises(UserError, match="previous_end_date"):
        compare_spending(
            session,
            CompareSpendingInput(
                **OCTOBER,
                previous_start_date=date(2026, 9, 30),
                previous_end_date=date(2026, 9, 1),
            ),
        )


# --- list_expenses ---


def test_list_expenses_most_recent_first_with_limit(session: Session):
    _save(session, amount=Decimal(1), spent_at=OCT_1)
    _save(session, amount=Decimal(2), spent_at=OCT_15)
    _save(session, amount=Decimal(3), spent_at=NOV_1)

    result = list_expenses(session, ListExpensesInput(limit=2))

    assert [e.amount for e in result] == [Decimal("3.00"), Decimal("2.00")]


def test_list_expenses_filters_by_merchant_partial_name(session: Session):
    _save(session, amount=Decimal(1), merchant="Tambo+ San Isidro")
    _save(session, amount=Decimal(2), merchant="Wong")

    result = list_expenses(session, ListExpensesInput(merchant="tambo"))

    assert [e.merchant for e in result] == ["Tambo+ San Isidro"]


def test_list_expenses_largest_first(session: Session):
    _save(session, amount=Decimal(5), spent_at=OCT_1)
    _save(session, amount=Decimal(50), spent_at=OCT_1)
    _save(session, amount=Decimal(20), spent_at=OCT_15)

    result = list_expenses(session, ListExpensesInput(order_by=ExpenseOrder.AMOUNT))

    assert [e.amount for e in result] == [Decimal(50), Decimal(20), Decimal(5)]


def test_list_expenses_missing_category_or_description(session: Session):
    _save(session, amount=Decimal(1), category="food", description="lunch")
    _save(session, amount=Decimal(2), description="taxi")
    _save(session, amount=Decimal(3), category="food")

    no_category = list_expenses(
        session, ListExpensesInput(missing=MissingField.CATEGORY)
    )
    no_description = list_expenses(
        session, ListExpensesInput(missing=MissingField.DESCRIPTION)
    )

    assert [e.amount for e in no_category] == [Decimal(2)]
    assert [e.amount for e in no_description] == [Decimal(3)]


# --- find_merchant / set_merchant_category ---


def test_find_merchant_by_partial_name(session: Session):
    set_merchant_category(
        session, SetMerchantCategoryInput(merchant="Tambo", category="food")
    )
    _save(session, amount=Decimal(1), merchant="Wong")

    result = find_merchant(session, FindMerchantInput(query="tam"))

    assert [(m.name, m.category) for m in result] == [("Tambo", "food")]


def test_set_merchant_category_backfills_uncategorized_expenses(session: Session):
    _save(session, amount=Decimal(1), merchant="Temu")
    _save(session, amount=Decimal(2), merchant="Temu")
    _save(session, amount=Decimal(3), merchant="Temu", category="food")  # keeps its own

    result = set_merchant_category(
        session, SetMerchantCategoryInput(merchant="temu", category="shopping")
    )

    assert result.expenses_updated == 2
    assert result.merchant.category == "shopping"
    categories = {
        e.amount: e.category for e in list_expenses(session, ListExpensesInput())
    }
    assert categories == {
        Decimal("1.00"): "shopping",
        Decimal("2.00"): "shopping",
        Decimal("3.00"): "food",
    }


# --- categories ---


def test_list_categories_alphabetically(session: Session):
    assert list_categories(session) == ["food", "shopping", "transport"]


def test_create_category_stores_it_in_lowercase(session: Session):
    name = create_category(session, CreateCategoryInput(name="  Pets "))

    assert name == "pets"
    assert "pets" in list_categories(session)
    _save(session, amount=Decimal(30), category="PETS")


def test_create_category_rejects_existing_name(session: Session):
    with pytest.raises(UserError, match="already exists"):
        create_category(session, CreateCategoryInput(name="Food"))


def test_create_category_rejects_blank_name():
    with pytest.raises(ValidationError):
        CreateCategoryInput(name="   ")


# --- merchant_reference ---


def test_same_masked_name_with_other_digits_is_another_merchant(session: Session):
    _save(
        session,
        amount=Decimal(10),
        merchant="Edilberto Mac*",
        merchant_reference="606",
        category="food",
    )
    _save(
        session,
        amount=Decimal(5),
        merchant="Edilberto Mac*",
        merchant_reference="112",
        category="transport",
    )

    again = save_expense(
        session,
        SaveExpenseInput(
            currency="PEN",
            amount=Decimal(1),
            merchant="edilberto mac*",
            merchant_reference="606",
        ),
    )

    assert (again.merchant, again.merchant_reference) == ("Edilberto Mac*", "606")
    assert again.category == "food"
    merchants = find_merchant(session, FindMerchantInput(query="edilberto"))
    assert {(m.reference, m.category) for m in merchants} == {
        ("606", "food"),
        ("112", "transport"),
    }


def test_merchant_without_reference_is_not_one_with_reference(session: Session):
    _save(session, amount=Decimal(10), merchant="Bembos", category="food")

    result = save_expense(
        session,
        SaveExpenseInput(
            currency="PEN", amount=Decimal(1), merchant="Bembos", merchant_reference="1"
        ),
    )

    assert result.category is None


def test_merchant_reference_requires_merchant():
    with pytest.raises(ValidationError, match="requires merchant"):
        SaveExpenseInput(currency="PEN", amount=Decimal(1), merchant_reference="606")


# --- update_expense ---


def test_update_expense_changes_only_given_fields(session: Session):
    saved = save_expense(
        session,
        SaveExpenseInput(
            currency="PEN",
            amount=Decimal(100),
            merchant="Self",
            category="shopping",
            payment_method=PaymentMethod.DIGITAL_WALLET,
            spent_at=OCT_15,
        ),
    )

    result = update_expense(
        session, UpdateExpenseInput(id=saved.id, category="food", amount=Decimal(90))
    )

    assert (result.category, result.amount) == ("food", Decimal("90.00"))
    assert (result.merchant, result.payment_method, result.spent_at) == (
        "Self",
        PaymentMethod.DIGITAL_WALLET,
        OCT_15,
    )


def test_update_expense_moves_it_to_another_merchant(session: Session):
    saved = save_expense(
        session, SaveExpenseInput(currency="PEN", amount=Decimal(1), merchant="A")
    )

    result = update_expense(
        session,
        UpdateExpenseInput(id=saved.id, merchant="Esther Agu*", merchant_reference="9"),
    )

    assert (result.merchant, result.merchant_reference) == ("Esther Agu*", "9")


def test_update_expense_rejects_unknown_id(session: Session):
    with pytest.raises(UserError, match="no expense with id 999"):
        update_expense(session, UpdateExpenseInput(id=999, category="food"))


def test_delete_expense_removes_it_and_returns_it(session: Session):
    saved = save_expense(
        session, SaveExpenseInput(currency="PEN", amount=Decimal(5), merchant="A")
    )

    deleted = delete_expense(session, DeleteExpenseInput(id=saved.id))

    assert deleted == saved
    assert session.get(Expense, saved.id) is None


def test_delete_expense_ignores_its_payment_notice(session: Session):
    email = _email(session, "g-1", SenderKind.PAYMENT)
    expense_id = _save(session, amount=Decimal(5), source_email_id="g-1")

    delete_expense(session, DeleteExpenseInput(id=expense_id))

    assert email.status == EmailStatus.IGNORED


def test_delete_expense_reopens_its_receipts(session: Session):
    receipt = _email(session, "r-1", SenderKind.STORE)
    expense_id = _save(session, amount=Decimal(5))
    attach_receipt(
        session,
        AttachReceiptInput(
            expense_id=expense_id, gmail_id="r-1", items=[ItemInput(description="Pen")]
        ),
    )

    delete_expense(session, DeleteExpenseInput(id=expense_id))

    assert (receipt.status, receipt.expense_id) == (EmailStatus.PENDING, None)
    assert session.scalars(select(ExpenseItem)).all() == []


def test_delete_expense_rejects_unknown_id(session: Session):
    with pytest.raises(UserError, match="no expense with id 999"):
        delete_expense(session, DeleteExpenseInput(id=999))


def test_update_expense_rejects_unknown_category(session: Session):
    saved = save_expense(session, SaveExpenseInput(currency="PEN", amount=Decimal(1)))

    with pytest.raises(UserError, match="Unknown category"):
        update_expense(session, UpdateExpenseInput(id=saved.id, category="pets"))


# --- attach_receipt ---


def _attach(session: Session, **fields):
    return attach_receipt(session, AttachReceiptInput(**fields))


def test_attach_receipt_completes_the_expense_and_closes_the_email(session: Session):
    set_merchant_category(
        session, SetMerchantCategoryInput(merchant="Pharmacy", category="shopping")
    )
    receipt = _email(session, "r-1", SenderKind.STORE)
    expense_id = _save(session, amount=Decimal("273.70"), merchant="IKF*ONLINE")

    result = _attach(
        session,
        expense_id=expense_id,
        gmail_id="r-1",
        merchant="Pharmacy",
        description="Collagen and sunscreen",
        items=[
            ItemInput(description="Collagen 300 g", amount=Decimal("189.90")),
            ItemInput(description="Sunscreen SPF 50"),
        ],
    )

    assert (result.merchant, result.category, result.description) == (
        "Pharmacy",
        "shopping",
        "Collagen and sunscreen",
    )
    assert [(item.description, item.amount) for item in result.items] == [
        ("Collagen 300 g", Decimal("189.90")),
        ("Sunscreen SPF 50", None),
    ]
    assert (receipt.status, receipt.expense_id) == (EmailStatus.PROCESSED, expense_id)
    # The payment's amount is never changed by a receipt.
    assert result.amount == Decimal("273.70")


def test_attach_receipt_replaces_the_items(session: Session):
    _email(session, "r-1", SenderKind.STORE)
    _email(session, "r-2", SenderKind.STORE)
    expense_id = _save(session, amount=Decimal(10))
    _attach(
        session, expense_id=expense_id, gmail_id="r-1", items=[{"description": "A"}]
    )

    result = _attach(
        session, expense_id=expense_id, gmail_id="r-2", items=[{"description": "B"}]
    )

    assert [item.description for item in result.items] == ["B"]


def test_attach_receipt_refuses_a_payment_notice(session: Session):
    _email(session, "g-1", SenderKind.PAYMENT)
    expense_id = _save(session, amount=Decimal(10))

    with pytest.raises(UserError, match="payment notice.*save_expense"):
        _attach(session, expense_id=expense_id, gmail_id="g-1")


def test_attach_receipt_asks_for_the_kind_of_a_sender_without_one(session: Session):
    _email(session, "r-1", None)
    expense_id = _save(session, amount=Decimal(10))

    with pytest.raises(UserError, match="set_sender_kind"):
        _attach(session, expense_id=expense_id, gmail_id="r-1")


def test_attach_receipt_rejects_unknown_expense_or_closed_email(session: Session):
    _email(session, "r-1", SenderKind.STORE)
    expense_id = _save(session, amount=Decimal(10))
    _attach(session, expense_id=expense_id, gmail_id="r-1")

    with pytest.raises(UserError, match="no expense with id 999"):
        _attach(session, expense_id=999, gmail_id="r-1")
    for gmail_id in ("r-1", "r-404"):
        with pytest.raises(UserError, match="no pending email"):
            _attach(session, expense_id=expense_id, gmail_id=gmail_id)


def test_list_expenses_filters_by_amount(session: Session):
    _save(session, amount=Decimal("87.30"), spent_at=OCT_1)
    _save(session, amount=Decimal("87.31"), spent_at=OCT_1)

    result = list_expenses(session, ListExpensesInput(amount=Decimal("87.30")))

    assert [expense.amount for expense in result] == [Decimal("87.30")]


# --- search_items ---


def _with_items(session: Session, currency: str, spent_at: datetime, *items) -> None:
    gmail_id = f"r-{currency}-{spent_at:%m%d}"
    _email(session, gmail_id, SenderKind.STORE)
    expense_id = _save(
        session,
        currency=currency,
        amount=Decimal(100),
        merchant="Pharmacy",
        spent_at=spent_at,
    )
    _attach(
        session,
        expense_id=expense_id,
        gmail_id=gmail_id,
        items=[
            ItemInput(description=description, amount=amount)
            for description, amount in items
        ],
    )


def test_search_items_lists_matches_and_totals_per_currency(session: Session):
    _with_items(
        session,
        "PEN",
        OCT_1,
        ("Collagen 300 g", Decimal("189.90")),
        ("Sunscreen", Decimal(50)),
    )
    _with_items(session, "PEN", OCT_15, ("collagen sachets", Decimal("10.10")))
    _with_items(session, "USD", OCT_15, ("Collagen", None))
    _with_items(session, "PEN", NOV_1, ("Collagen", Decimal(1)))

    result = search_items(session, SearchItemsInput(query="COLLAGEN", **OCTOBER))

    assert [(item.description, item.currency) for item in result.items] == [
        ("collagen sachets", "PEN"),
        ("Collagen", "USD"),
        ("Collagen 300 g", "PEN"),
    ]
    assert result.items[0].merchant == "Pharmacy"
    # The USD item has no price, so it adds no total.
    assert [(t.currency, t.total, t.count) for t in result.totals] == [
        ("PEN", Decimal("200.00"), 2)
    ]


def test_search_items_totals_count_beyond_the_limit(session: Session):
    _with_items(session, "PEN", OCT_1, ("Pen", Decimal(1)), ("Pen", Decimal(2)))

    result = search_items(session, SearchItemsInput(query="pen", limit=1))

    assert len(result.items) == 1
    assert result.totals[0].total == Decimal(3)
