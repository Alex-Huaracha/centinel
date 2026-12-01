from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from centinel.db.models import TemplateLine
from centinel.emails.gmail import FoundEmail
from centinel.emails.preview import preview
from centinel.emails.schemas import ListPendingEmailsInput
from centinel.emails.service import list_pending_emails
from centinel.emails.templates import OMITTED
from tests.emails.test_service import LEGAL, SHOP, FakeGmail, _add, _with_legal


def _gmail() -> FakeGmail:
    gmail = FakeGmail(
        [
            FoundEmail("old", SHOP, datetime(2026, 10, 1, 9, 0, tzinfo=UTC)),
            FoundEmail("new", SHOP, datetime(2026, 10, 2, 9, 0, tzinfo=UTC)),
        ]
    )
    gmail.raws = {
        "old": b"To: Juan Perez <juan@mail.example>\r\nSubject: Pedido\r\n\r\nviejo",
        "new": (
            b"To: Juan Perez <juan@mail.example>\r\nSubject: Juan, tu pedido\r\n\r\n"
            b"Hola Juan\r\nCelular: 984 123 456\r\nTotal: S/ 20.00"
        ),
    }
    return gmail


def test_preview_shows_the_newest_emails_as_the_agent_reads_them(
    session: Session,
):
    shown = preview(session, _gmail(), [SHOP], days=30, limit=1)

    assert shown == (
        f"=== {SHOP} · 2026-10-02 09:00 · new\n"
        "Subject: [private], tu pedido\n\n"
        "Hola [private]\nCelular: [phone]\nTotal: S/ 20.00"
    )


def test_preview_skips_emails_deleted_from_gmail(session: Session):
    gmail = _gmail()
    del gmail.raws["new"]

    assert preview(session, gmail, [SHOP], days=30, limit=5).endswith("viejo")


def test_preview_says_when_there_are_no_emails(session: Session):
    assert preview(session, FakeGmail(), [SHOP], days=7, limit=5) == (
        f"No emails from {SHOP} in the last 7 days."
    )


def _template_lines(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(TemplateLine)) or 0


def test_preview_leaves_out_the_template_without_learning(session: Session):
    gmail = _with_legal(3)
    _add(session, SHOP, gmail)
    # The agent read the first two: the legal line is template now.
    list_pending_emails(session, gmail, ListPendingEmailsInput(limit=2))
    learned = _template_lines(session)

    shown = preview(session, gmail, [SHOP], days=30, limit=1)

    assert LEGAL not in shown
    assert OMITTED in shown
    assert _template_lines(session) == learned
