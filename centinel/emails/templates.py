"""Leave out of an email the long lines its sender repeats in every email.

Banks and stores end their emails with the same legal notices, often longer
than the notice itself. Centinel counts, per sender, in how many emails each
long line came, keeping only the line's hash, never its text. A line that came
in MIN_EMAILS_SEEN earlier emails of the sender is template, not data about
this purchase, and is replaced by OMITTED.

Short lines are never left out: labels such as "Medio de pago: Tarjeta" repeat
too and carry data. Nor are lines with an amount.
"""

import hashlib
import re

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from centinel.db.models import TemplateLine, TrackedEmail, TrackedSender

# Measured on real notices: their legal paragraphs run 150 to 750 characters,
# while labels and data lines stay well below 100.
MIN_LINE_LENGTH = 100
MIN_EMAILS_SEEN = 2
OMITTED = "[repeated text omitted]"

# A currency symbol or ISO code next to a number.
_AMOUNT = re.compile(r"(?:S/|\$|€|\b[A-Z]{3}\b)\s*\d|\d\s*[A-Z]{3}\b")


def _hash(line: str) -> str:
    return hashlib.sha256(line.encode()).hexdigest()


def _candidates(text: str) -> dict[str, str]:
    """The lines that may be template, by hash."""
    return {
        _hash(line): line
        for line in text.splitlines()
        if len(line) >= MIN_LINE_LENGTH and not _AMOUNT.search(line)
    }


def drop_template(
    session: Session,
    sender: TrackedSender | None,
    text: str,
    email: TrackedEmail | None = None,
) -> str:
    """The text without the lines its sender repeated in earlier emails.

    email is the tracked email the text comes from, if any: when it was
    counted already, its own lines are not taken as earlier ones.
    """
    candidates = _candidates(text)
    if sender is None or not candidates:
        return text
    seen = session.execute(
        select(TemplateLine.line_hash, TemplateLine.emails_seen).where(
            TemplateLine.sender_id == sender.id,
            TemplateLine.line_hash.in_(candidates),
        )
    )
    own = 1 if email is not None and email.template_counted else 0
    template = {
        line_hash for line_hash, count in seen if count - own >= MIN_EMAILS_SEEN
    }

    lines: list[str] = []
    for line in text.splitlines():
        if _hash(line) not in template:
            lines.append(line)
        elif not lines or lines[-1] != OMITTED:
            lines.append(OMITTED)
    return "\n".join(lines)


def learn_template(session: Session, email: TrackedEmail, text: str) -> None:
    """Count the email's long lines in its sender's template, once per email.

    The caller commits.
    """
    if email.template_counted:
        return
    email.template_counted = True
    candidates = _candidates(text)
    if not candidates:
        return
    stmt = insert(TemplateLine).values(
        [{"sender_id": email.sender_id, "line_hash": h} for h in candidates]
    )
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=[TemplateLine.sender_id, TemplateLine.line_hash],
            set_={"emails_seen": TemplateLine.emails_seen + 1},
        )
    )
