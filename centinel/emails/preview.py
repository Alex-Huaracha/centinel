"""Show the recent emails of the tracked senders as the agent would read them.

A dry run of the email intake: the emails are read, their personal data hidden
and their sender's template left out exactly as list_pending_emails does, then
printed here. Nothing reaches the model, and nothing is written to the
database: the emails stay pending and the template learns nothing.

    uv run python -m centinel.emails.preview                  # every tracked sender
    uv run python -m centinel.emails.preview orders@shop.example --limit 2
"""

import argparse
import io
import sys
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from centinel.config import get_settings
from centinel.db.engine import create_db_engine, create_session_factory
from centinel.db.models import TrackedEmail, TrackedSender
from centinel.emails.gmail import Gmail, GmailError, GmailScript
from centinel.emails.service import list_senders, read_email


def preview(
    session: Session, gmail: Gmail, senders: Sequence[str], days: int, limit: int
) -> str:
    """The newest emails of the senders, up to limit, as the agent reads them.

    Read-only: the session is only queried.
    """
    found = sorted(
        gmail.search(list(senders), days),
        key=lambda email: email.received_at,
        reverse=True,
    )
    if not found:
        return f"No emails from {', '.join(senders)} in the last {days} days."

    blocks: list[str] = []
    for email in found[:limit]:
        raw = gmail.get_raw(email.gmail_id)
        if raw is None:
            continue
        sender = session.scalar(
            select(TrackedSender).where(TrackedSender.email == email.sender)
        )
        tracked = session.scalar(
            select(TrackedEmail).where(TrackedEmail.gmail_id == email.gmail_id)
        )
        subject, text = read_email(session, raw, sender, tracked)
        blocks.append(
            f"=== {email.sender} · {email.received_at:%Y-%m-%d %H:%M} · "
            f"{email.gmail_id}\nSubject: {subject}\n\n{text}"
        )
    return "\n\n".join(blocks)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m centinel.emails.preview",
        description="Show recent emails as the agent would read them, with "
        "personal data hidden. Nothing is sent to the model or saved.",
    )
    parser.add_argument(
        "senders", nargs="*", help="Addresses to read. Default: the tracked ones."
    )
    parser.add_argument(
        "--days",
        type=int,
        default=get_settings().email_lookback_days,
        help="How many days back to look.",
    )
    parser.add_argument(
        "--limit", type=int, default=5, help="How many emails to show, newest first."
    )
    args = parser.parse_args(argv)

    gmail = GmailScript.from_settings()
    if gmail is None:
        sys.exit("Email intake is not set up, see apps_script/README.md.")
    # Windows consoles may not default to UTF-8, and emails have accents.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    with create_session_factory(create_db_engine())() as session:
        senders = args.senders or [sender.email for sender in list_senders(session)]
        if not senders:
            sys.exit("No tracked senders. Pass the addresses to read.")
        try:
            print(preview(session, gmail, senders, args.days, args.limit))
        except GmailError as error:
            sys.exit(str(error))
        # Nothing to keep; a preview never writes.
        session.rollback()


if __name__ == "__main__":
    main()
