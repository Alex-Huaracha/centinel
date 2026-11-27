from datetime import UTC, datetime

from centinel.emails.gmail import FoundEmail
from centinel.emails.preview import preview
from tests.emails.test_service import SHOP, FakeGmail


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


def test_preview_shows_the_newest_emails_as_the_agent_reads_them():
    shown = preview(_gmail(), [SHOP], days=30, limit=1)

    assert shown == (
        f"=== {SHOP} · 2026-10-02 09:00 · new\n"
        "Subject: [private], tu pedido\n\n"
        "Hola [private]\nCelular: [phone]\nTotal: S/ 20.00"
    )


def test_preview_skips_emails_deleted_from_gmail():
    gmail = _gmail()
    del gmail.raws["new"]

    assert preview(gmail, [SHOP], days=30, limit=5).endswith("viejo")


def test_preview_says_when_there_are_no_emails():
    assert preview(FakeGmail(), [SHOP], days=7, limit=5) == (
        f"No emails from {SHOP} in the last 7 days."
    )
