from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from centinel.config import get_settings
from centinel.db.models import EmailStatus, SenderKind, TemplateLine, TrackedEmail
from centinel.emails.gmail import FoundEmail, GmailError
from centinel.emails.schemas import (
    AddSenderInput,
    IgnoreEmailInput,
    ListPendingEmailsInput,
    SenderInput,
    SenderOut,
    SetSenderKindInput,
)
from centinel.emails.service import (
    MAX_TEXT_LENGTH,
    add_sender,
    get_pending_summary,
    ignore_email,
    list_pending_emails,
    list_senders,
    remove_sender,
    set_sender_kind,
    sync_emails,
)
from centinel.emails.templates import OMITTED
from centinel.errors import UserError
from centinel.expenses.schemas import SaveExpenseInput
from centinel.expenses.service import save_expense

YAPE = "notificaciones@yape.example"
SHOP = "orders@shop.example"
OCT_1 = datetime(2026, 10, 1, tzinfo=UTC)


def _found(gmail_id: str, sender: str = YAPE) -> FoundEmail:
    return FoundEmail(gmail_id=gmail_id, sender=sender, received_at=OCT_1)


class FakeGmail:
    """Returns all its emails on every search, like Gmail's loose from: match."""

    def __init__(self, emails: list[FoundEmail] | None = None, fail: bool = False):
        self.emails = emails or []
        self.fail = fail
        self.searches: list[list[str]] = []
        # Emails missing here count as deleted from Gmail.
        self.raws: dict[str, bytes] = {}

    def search(self, senders: list[str], days: int) -> list[FoundEmail]:
        if self.fail:
            raise GmailError("The Gmail script answered HTTP 500.")
        self.searches.append(senders)
        return self.emails

    def get_raw(self, gmail_id: str) -> bytes | None:
        return self.raws.get(gmail_id)


def _sender(email: str, kind: SenderKind = SenderKind.PAYMENT) -> AddSenderInput:
    return AddSenderInput(email=email, kind=kind)


def _add(session: Session, email: str, gmail: FakeGmail | None = None) -> str:
    kind = SenderKind.STORE if email == SHOP else SenderKind.PAYMENT
    return add_sender(session, _sender(email, kind), gmail).email


def _addresses(session: Session) -> list[str]:
    return [sender.email for sender in list_senders(session)]


def _tracked(session: Session) -> list[tuple[str, str, EmailStatus]]:
    return [
        (email.gmail_id, email.sender.email, email.status)
        for email in session.scalars(select(TrackedEmail).order_by(TrackedEmail.id))
    ]


# --- add_sender / list_senders / remove_sender ---


def test_add_sender_stores_it_in_lowercase(session: Session):
    assert _add(session, "  Notificaciones@Yape.example ") == YAPE
    assert _addresses(session) == [YAPE]


def test_add_sender_rejects_tracked_address(session: Session):
    _add(session, YAPE)

    with pytest.raises(UserError, match="already tracked"):
        _add(session, YAPE.upper())


@pytest.mark.parametrize("email", ["yape", "yape@", "a b@yape.example", ""])
def test_sender_input_rejects_invalid_address(email: str):
    with pytest.raises(ValidationError):
        SenderInput(email=email)


def test_add_sender_records_its_recent_emails(session: Session):
    gmail = FakeGmail([_found("g-1"), _found("g-2")])

    result = add_sender(session, _sender(YAPE), gmail)

    assert result.emails_found == 2
    assert _tracked(session) == [
        ("g-1", YAPE, EmailStatus.PENDING),
        ("g-2", YAPE, EmailStatus.PENDING),
    ]


def test_add_sender_finding_nothing_hints_at_a_typo(session: Session):
    gmail = FakeGmail([_found("g-1")])

    result = add_sender(session, _sender("notificaciones@yap.example"), gmail)

    assert result.emails_found == 0


def test_add_sender_without_gmail_reports_no_count(session: Session):
    assert add_sender(session, _sender(YAPE)).emails_found is None


def test_add_sender_keeps_sender_when_gmail_fails(session: Session):
    with pytest.raises(UserError, match="was added, but"):
        _add(session, YAPE, FakeGmail(fail=True))

    assert _addresses(session) == [YAPE]


def test_list_senders_alphabetically_with_their_kind(session: Session):
    _add(session, SHOP)
    _add(session, YAPE)

    assert list_senders(session) == [
        SenderOut(email=YAPE, kind=SenderKind.PAYMENT),
        SenderOut(email=SHOP, kind=SenderKind.STORE),
    ]


def test_add_sender_requires_a_kind():
    with pytest.raises(ValidationError):
        AddSenderInput.model_validate({"email": YAPE})


def test_set_sender_kind_changes_it(session: Session):
    _add(session, SHOP)

    result = set_sender_kind(
        session, SetSenderKindInput(email=SHOP.upper(), kind=SenderKind.PAYMENT)
    )

    assert result == SenderOut(email=SHOP, kind=SenderKind.PAYMENT)
    assert list_senders(session)[0].kind == SenderKind.PAYMENT


def test_set_sender_kind_lists_tracked_ones_when_unknown(session: Session):
    _add(session, YAPE)

    with pytest.raises(UserError, match=f"Tracked senders: {YAPE}"):
        set_sender_kind(session, SetSenderKindInput(email=SHOP, kind=SenderKind.STORE))


def test_remove_sender_forgets_its_emails(session: Session):
    _add(session, YAPE, FakeGmail([_found("g-1")]))
    _add(session, SHOP)

    assert remove_sender(session, SenderInput(email=YAPE)) == YAPE

    assert _addresses(session) == [SHOP]
    assert _tracked(session) == []


def test_remove_sender_lists_tracked_ones_when_unknown(session: Session):
    _add(session, YAPE)

    with pytest.raises(UserError, match=f"Tracked senders: {YAPE}"):
        remove_sender(session, SenderInput(email="notificaciones@yap.example"))


# --- sync_emails ---


def test_sync_emails_records_only_new_ones(session: Session):
    gmail = FakeGmail([_found("g-1")])
    _add(session, YAPE, gmail)
    gmail.emails.append(_found("g-2"))

    assert sync_emails(session, gmail) == 2

    assert [gmail_id for gmail_id, _, _ in _tracked(session)] == ["g-1", "g-2"]


def test_sync_emails_searches_all_tracked_senders(session: Session):
    _add(session, YAPE)
    _add(session, SHOP)
    gmail = FakeGmail([_found("g-1"), _found("s-1", SHOP)])

    sync_emails(session, gmail)

    assert sorted(gmail.searches[0]) == [YAPE, SHOP]
    assert [sender for _, sender, _ in _tracked(session)] == [YAPE, SHOP]


def test_sync_emails_ignores_similar_addresses(session: Session):
    _add(session, YAPE)
    gmail = FakeGmail([_found("g-1", "promo." + YAPE)])

    assert sync_emails(session, gmail) == 0
    assert _tracked(session) == []


def test_sync_emails_without_senders_does_not_call_gmail(session: Session):
    gmail = FakeGmail()

    assert sync_emails(session, gmail) == 0
    assert gmail.searches == []


# --- list_pending_emails / ignore_email ---

RAW = b"Subject: Yapeo\r\n\r\nS/ 20.00"


def _pending_setup(session: Session, count: int) -> FakeGmail:
    gmail = FakeGmail(
        [
            FoundEmail(
                gmail_id=f"g-{day}",
                sender=YAPE,
                received_at=datetime(2026, 10, day, tzinfo=UTC),
            )
            for day in range(count, 0, -1)  # Gmail answers newest first
        ]
    )
    gmail.raws = {email.gmail_id: RAW for email in gmail.emails}
    _add(session, YAPE, gmail)
    return gmail


def _list(session: Session, gmail: FakeGmail | None, limit: int = 10):
    return list_pending_emails(session, gmail, ListPendingEmailsInput(limit=limit))


def test_list_pending_emails_oldest_first_with_text(session: Session):
    gmail = _pending_setup(session, 3)

    result = _list(session, gmail, limit=2)

    assert [email.gmail_id for email in result.emails] == ["g-1", "g-2"]
    assert result.emails[0].subject == "Yapeo"
    assert result.emails[0].text == "S/ 20.00"
    assert result.emails[0].sender_kind == SenderKind.PAYMENT
    assert result.remaining == 1


def test_list_pending_emails_hides_personal_data(
    session: Session, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(get_settings(), "private_terms", ["Juan", "Arequipa 1234"])
    gmail = _pending_setup(session, 1)
    gmail.raws["g-1"] = (
        b"Subject: Juan, tu pedido\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n"
        b"Enviar a: Av. Arequipa 1234\r\nCelular: 984 123 456\r\nTotal: S/ 20.00"
    )

    email = _list(session, gmail).emails[0]

    assert email.subject == "[private], tu pedido"
    assert email.text == "Enviar a: Av. [private]\nCelular: [phone]\nTotal: S/ 20.00"


def test_list_pending_emails_hides_the_recipients_name(session: Session):
    gmail = _pending_setup(session, 1)
    gmail.raws["g-1"] = (
        b"To: Juan Perez <juan@mail.example>\r\nSubject: Juan, tu pedido\r\n\r\n"
        b"Hola JUAN PEREZ, total: S/ 20.00"
    )

    email = _list(session, gmail).emails[0]

    assert email.subject == "[private], tu pedido"
    assert email.text == "Hola [private], total: S/ 20.00"


def test_list_pending_emails_finds_new_ones(session: Session):
    gmail = _pending_setup(session, 1)
    gmail.emails.append(_found("g-new"))
    gmail.raws["g-new"] = RAW

    result = _list(session, gmail)

    assert {email.gmail_id for email in result.emails} == {"g-1", "g-new"}


def test_list_pending_emails_ignores_deleted_ones(session: Session):
    gmail = _pending_setup(session, 2)
    del gmail.raws["g-1"]

    result = _list(session, gmail)

    assert [email.gmail_id for email in result.emails] == ["g-2"]
    assert result.remaining == 0
    assert ("g-1", YAPE, EmailStatus.IGNORED) in _tracked(session)


def test_list_pending_emails_without_gmail_explains_setup(session: Session):
    with pytest.raises(UserError, match="not set up"):
        _list(session, None)


def test_saving_an_email_expense_marks_it_processed(session: Session):
    gmail = _pending_setup(session, 2)

    save_expense(
        session,
        SaveExpenseInput(currency="PEN", amount=Decimal(20), source_email_id="g-1"),
    )

    assert [email.gmail_id for email in _list(session, gmail).emails] == ["g-2"]
    assert ("g-1", YAPE, EmailStatus.PROCESSED) in _tracked(session)


def test_ignored_email_is_not_read_again(session: Session):
    gmail = _pending_setup(session, 2)

    assert ignore_email(session, IgnoreEmailInput(gmail_id="g-1")) == "g-1"

    assert [email.gmail_id for email in _list(session, gmail).emails] == ["g-2"]


def test_ignore_email_rejects_unknown_or_done_email(session: Session):
    _pending_setup(session, 1)
    ignore_email(session, IgnoreEmailInput(gmail_id="g-1"))

    for gmail_id in ("g-1", "g-404"):
        with pytest.raises(UserError, match="no pending email"):
            ignore_email(session, IgnoreEmailInput(gmail_id=gmail_id))


def test_sender_added_again_keeps_registered_emails_processed(session: Session):
    gmail = _pending_setup(session, 2)
    save_expense(
        session,
        SaveExpenseInput(currency="PEN", amount=Decimal(20), source_email_id="g-1"),
    )
    remove_sender(session, SenderInput(email=YAPE))

    _add(session, YAPE, gmail)

    assert sorted(_tracked(session)) == [
        ("g-1", YAPE, EmailStatus.PROCESSED),
        ("g-2", YAPE, EmailStatus.PENDING),
    ]


# --- get_pending_summary ---


def test_pending_summary_lists_pending_emails_without_reading_them(session: Session):
    gmail = _pending_setup(session, 2)
    gmail.raws = {}  # Reading any email would find it deleted.
    ignore_email(session, IgnoreEmailInput(gmail_id="g-1"))

    result = get_pending_summary(session, gmail)

    assert [(e.gmail_id, e.sender_kind) for e in result.emails] == [
        ("g-2", SenderKind.PAYMENT)
    ]
    assert result.remaining_emails == 0
    assert ("g-2", YAPE, EmailStatus.PENDING) in _tracked(session)


def test_pending_summary_finds_new_emails(session: Session):
    gmail = _pending_setup(session, 1)
    gmail.emails.append(_found("g-new"))

    result = get_pending_summary(session, gmail)

    assert {email.gmail_id for email in result.emails} == {"g-1", "g-new"}


def test_pending_summary_counts_incomplete_expenses(session: Session):
    for fields in (
        {"category": "food", "description": "Lunch"},
        {"category": "food"},
        {"description": ""},
    ):
        save_expense(
            session, SaveExpenseInput(currency="PEN", amount=Decimal(5), **fields)
        )

    result = get_pending_summary(session, None)

    assert result.emails == []
    assert result.expenses_without_category == 1
    assert result.expenses_without_description == 2


# --- template ---

LEGAL = (
    "Este correo es generado automaticamente. La tienda nunca te pedira tu clave "
    "por correo ni por telefono, y no se responsabiliza por enlaces de terceros."
)


def _with_legal(count: int, *extra: str) -> FakeGmail:
    """A store's emails, a day apart, all ending in the same legal line."""
    gmail = FakeGmail(
        [
            FoundEmail(
                gmail_id=f"t-{day}",
                sender=SHOP,
                received_at=datetime(2026, 10, day, tzinfo=UTC),
            )
            for day in range(1, count + 1)
        ]
    )
    gmail.raws = {
        email.gmail_id: (
            f"Subject: Pedido\r\n\r\nTotal: S/ {day}0.00\r\n"
            + "".join(f"{line}\r\n" for line in extra)
            + LEGAL
        ).encode()
        for day, email in enumerate(gmail.emails, start=1)
    }
    return gmail


def _read_one_by_one(session: Session, gmail: FakeGmail) -> list[str]:
    """The text of each email as the agent reads it, closing it after."""
    texts = []
    for _ in gmail.emails:
        email = _list(session, gmail, limit=1).emails[0]
        texts.append(email.text)
        ignore_email(session, IgnoreEmailInput(gmail_id=email.gmail_id))
    return texts


def test_line_repeated_in_two_earlier_emails_is_left_out(session: Session):
    gmail = _with_legal(4)
    _add(session, SHOP, gmail)

    texts = _read_one_by_one(session, gmail)

    assert [LEGAL in text for text in texts] == [True, True, False, False]
    assert texts[2] == f"Total: S/ 30.00\n{OMITTED}"


def test_email_read_again_is_counted_once(session: Session):
    gmail = _with_legal(3)
    _add(session, SHOP, gmail)

    for _ in range(3):
        first = _list(session, gmail, limit=1).emails[0]

    # Only t-1 was counted, however many times it was read.
    assert first.gmail_id == "t-1"
    assert LEGAL in first.text
    assert session.scalars(select(TemplateLine.emails_seen)).all() == [1]


def test_lines_with_an_amount_or_short_are_never_left_out(session: Session):
    card = "Medio de pago: Tarjeta de debito"
    long_amount = "Total pagado con tu tarjeta de credito terminada en [card]: " + (
        "S/ 99.00, incluye el impuesto general a las ventas y el costo de envio."
    )
    gmail = _with_legal(3, card, long_amount)
    _add(session, SHOP, gmail)

    last = _read_one_by_one(session, gmail)[-1]

    assert card in last
    assert long_amount in last
    assert LEGAL not in last


def test_removing_a_sender_forgets_its_template(session: Session):
    gmail = _with_legal(1)
    _add(session, SHOP, gmail)
    _list(session, gmail)

    remove_sender(session, SenderInput(email=SHOP))

    assert session.scalars(select(TemplateLine)).all() == []


def test_long_text_is_cut(session: Session):
    gmail = _pending_setup(session, 1)
    gmail.raws["g-1"] = b"Subject: Yapeo\r\n\r\n" + b"x" * (MAX_TEXT_LENGTH + 100)

    assert len(_list(session, gmail).emails[0].text) == MAX_TEXT_LENGTH
