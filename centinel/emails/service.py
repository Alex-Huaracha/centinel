"""Business logic for the senders whose emails Centinel reads.

Same conventions as the expenses service: each function receives a session and
a schema input, and commits its own changes.
"""

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from centinel.config import get_settings
from centinel.db.models import EmailStatus, Expense, TrackedEmail, TrackedSender
from centinel.emails.gmail import Gmail, GmailError
from centinel.emails.parsing import (
    email_to_text,
    recipient_addresses,
    recipient_names,
)
from centinel.emails.privacy import redact
from centinel.emails.schemas import (
    AddSenderInput,
    AddSenderOut,
    IgnoreEmailInput,
    ListPendingEmailsInput,
    PendingEmailOut,
    PendingEmailsOut,
    PendingEmailSummary,
    PendingSummaryOut,
    SenderInput,
    SenderOut,
    SetSenderKindInput,
)
from centinel.emails.templates import drop_template, learn_template
from centinel.errors import UserError


def _find_sender(session: Session, email: str) -> TrackedSender | None:
    return session.scalar(select(TrackedSender).where(TrackedSender.email == email))


def list_senders(session: Session) -> list[SenderOut]:
    """Tracked addresses, alphabetically."""
    return [
        SenderOut(email=sender.email, kind=sender.kind)
        for sender in session.scalars(
            select(TrackedSender).order_by(TrackedSender.email)
        )
    ]


def _tracked_addresses(session: Session) -> str:
    return ", ".join(sender.email for sender in list_senders(session)) or "none"


def sync_emails(
    session: Session, gmail: Gmail, senders: list[TrackedSender] | None = None
) -> int:
    """Record new emails of the senders (all tracked ones by default) as pending.

    Searching the last days again on every sync, instead of remembering the last
    sync, keeps no extra state; emails already recorded are skipped.
    Returns how many emails of the senders were found, new or not.
    """
    if senders is None:
        senders = list(session.scalars(select(TrackedSender)))
    if not senders:
        return 0
    by_email = {sender.email: sender for sender in senders}
    found = [
        email
        for email in gmail.search(list(by_email), get_settings().email_lookback_days)
        # Gmail's from: also matches similar addresses; keep only exact ones.
        if email.sender in by_email
    ]

    ids = [email.gmail_id for email in found]
    known = set(
        session.scalars(
            select(TrackedEmail.gmail_id).where(TrackedEmail.gmail_id.in_(ids))
        )
    )
    # A sender added again may have emails that already became expenses.
    registered = set(
        session.scalars(
            select(Expense.source_email_id).where(Expense.source_email_id.in_(ids))
        )
    )
    session.add_all(
        TrackedEmail(
            gmail_id=email.gmail_id,
            sender=by_email[email.sender],
            received_at=email.received_at,
            status=EmailStatus.PROCESSED
            if email.gmail_id in registered
            else EmailStatus.PENDING,
        )
        for email in found
        if email.gmail_id not in known
    )
    session.commit()
    return len(found)


def add_sender(
    session: Session, data: AddSenderInput, gmail: Gmail | None = None
) -> AddSenderOut:
    """Start reading emails from an address and look for its recent ones."""
    # Email addresses are matched case-insensitively in practice.
    email = data.email.lower()
    if _find_sender(session, email) is not None:
        raise UserError(f"The sender {email} is already tracked.")
    sender = TrackedSender(email=email, kind=data.kind)
    session.add(sender)
    session.commit()

    if gmail is None:
        return AddSenderOut(email=email, kind=data.kind, emails_found=None)
    try:
        found = sync_emails(session, gmail, [sender])
    except GmailError as error:
        raise UserError(
            f"{email} was added, but its emails could not be searched. {error}"
        ) from error
    return AddSenderOut(email=email, kind=data.kind, emails_found=found)


def set_sender_kind(session: Session, data: SetSenderKindInput) -> SenderOut:
    """Say whether a tracked sender sends payment notices or store receipts."""
    email = data.email.lower()
    sender = _find_sender(session, email)
    if sender is None:
        raise UserError(
            f"The sender {email} is not tracked. Tracked senders: "
            f"{_tracked_addresses(session)}."
        )
    sender.kind = data.kind
    session.commit()
    return SenderOut(email=email, kind=data.kind)


def remove_sender(session: Session, data: SenderInput) -> str:
    """Stop reading emails from an address. Expenses it created are kept."""
    email = data.email.lower()
    sender = _find_sender(session, email)
    if sender is None:
        raise UserError(
            f"The sender {email} is not tracked. Tracked senders: "
            f"{_tracked_addresses(session)}."
        )
    session.delete(sender)
    session.commit()
    return email


# Enough for a receipt; long newsletters are cut so they don't flood the model.
MAX_TEXT_LENGTH = 5000


def read_email(
    session: Session,
    raw: bytes,
    sender: TrackedSender | None,
    email: TrackedEmail | None = None,
    learn: bool = False,
) -> tuple[str, str]:
    """Subject and text of an email as the agent reads them: personal data
    hidden and the sender's template left out.

    With learn, the email's lines are counted in its sender's template; only
    the agent's own reading does it, not a preview.
    """
    subject, text = email_to_text(raw)
    private_terms = [*get_settings().private_terms, *recipient_names(raw)]
    own_addresses = recipient_addresses(raw)
    # Hidden first, so not even the hash of personal data is kept.
    text = redact(text, private_terms, own_addresses)
    shown = drop_template(session, sender, text, email)
    if learn and email is not None:
        learn_template(session, email, text)
    return redact(subject, private_terms, own_addresses), shown[:MAX_TEXT_LENGTH]


def list_pending_emails(
    session: Session, gmail: Gmail | None, data: ListPendingEmailsInput
) -> PendingEmailsOut:
    """Look for new emails, then read the pending ones, oldest first."""
    if gmail is None:
        raise UserError("Email intake is not set up, see apps_script/README.md.")
    sync_emails(session, gmail)

    pending = select(TrackedEmail).where(TrackedEmail.status == EmailStatus.PENDING)
    emails: list[PendingEmailOut] = []
    for email in session.scalars(pending.order_by(TrackedEmail.received_at)):
        if len(emails) == data.limit:
            break
        raw = gmail.get_raw(email.gmail_id)
        if raw is None:
            # Deleted from Gmail before it was read; nothing left to register.
            email.status = EmailStatus.IGNORED
            continue
        subject, text = read_email(session, raw, email.sender, email, learn=True)
        emails.append(
            PendingEmailOut(
                gmail_id=email.gmail_id,
                sender=email.sender.email,
                sender_kind=email.sender.kind,
                received_at=email.received_at,
                subject=subject,
                text=text,
            )
        )
    session.commit()

    total = session.scalar(select(func.count()).select_from(pending.subquery()))
    return PendingEmailsOut(emails=emails, remaining=(total or 0) - len(emails))


PENDING_SUMMARY_LIMIT = 30


def get_pending_summary(session: Session, gmail: Gmail | None) -> PendingSummaryOut:
    """What is left to complete: the pending emails, found anew without reading
    their content, and how many expenses lack a category or a description."""
    if gmail is not None:
        sync_emails(session, gmail)
    pending = select(TrackedEmail).where(TrackedEmail.status == EmailStatus.PENDING)
    emails = [
        PendingEmailSummary(
            gmail_id=email.gmail_id,
            sender=email.sender.email,
            sender_kind=email.sender.kind,
            received_at=email.received_at,
        )
        for email in session.scalars(
            pending.order_by(TrackedEmail.received_at).limit(PENDING_SUMMARY_LIMIT)
        )
    ]
    total = session.scalar(select(func.count()).select_from(pending.subquery()))

    def count_expenses(*conditions) -> int:
        return session.scalar(select(func.count(Expense.id)).where(*conditions)) or 0

    return PendingSummaryOut(
        emails=emails,
        remaining_emails=(total or 0) - len(emails),
        expenses_without_category=count_expenses(Expense.category_id.is_(None)),
        expenses_without_description=count_expenses(
            or_(Expense.description.is_(None), Expense.description == "")
        ),
    )


def ignore_email(session: Session, data: IgnoreEmailInput) -> str:
    """Mark a pending email as not being an expense. Returns its id."""
    email = session.scalar(
        select(TrackedEmail).where(TrackedEmail.gmail_id == data.gmail_id)
    )
    if email is None or email.status != EmailStatus.PENDING:
        raise UserError(f"There is no pending email {data.gmail_id}.")
    email.status = EmailStatus.IGNORED
    session.commit()
    return data.gmail_id
