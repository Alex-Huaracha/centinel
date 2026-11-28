"""Inputs of the email intake service, written for the model like the expenses ones."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from centinel.db.models import SenderKind


class SenderInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    email: str = Field(
        max_length=320,
        pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
        description="Address the store or bank sends its receipts or alerts from.",
    )


KIND_DESCRIPTION = (
    '"payment" if the address tells that money left the user\'s accounts (bank, '
    'card or digital wallet notices): only these emails create expenses. "store" '
    "if it sends order receipts, which only tell what was bought."
)


class AddSenderInput(SenderInput):
    kind: SenderKind = Field(
        description=f"{KIND_DESCRIPTION} Decide it from the address and what the "
        "user says, tell the user which one you chose, and ask when unsure."
    )


class SetSenderKindInput(SenderInput):
    kind: SenderKind = Field(description=KIND_DESCRIPTION)


class SenderOut(BaseModel):
    email: str
    kind: SenderKind | None = Field(description="null: not set yet, ask the user.")


class AddSenderOut(BaseModel):
    email: str
    kind: SenderKind
    emails_found: int | None = Field(
        description=(
            "Emails from this sender in the recent past. 0 may mean a typo in the "
            "address. null when Gmail is not set up."
        )
    )


class ListPendingEmailsInput(BaseModel):
    limit: int = Field(
        default=10, ge=1, le=20, description="How many emails to read, oldest first."
    )


class IgnoreEmailInput(BaseModel):
    gmail_id: str = Field(min_length=1, max_length=100)


class PendingEmailOut(BaseModel):
    gmail_id: str = Field(
        description="Pass it as source_email_id to save_expense for a payment "
        "notice, or to attach_receipt for a store receipt."
    )
    sender: str
    sender_kind: SenderKind | None = Field(
        description="payment: a payment notice. store: a store receipt. null: "
        "ask the user and set it with set_sender_kind before handling the email."
    )
    received_at: datetime
    subject: str
    text: str


class PendingEmailsOut(BaseModel):
    emails: list[PendingEmailOut]
    remaining: int = Field(description="Pending emails not included in this answer.")


class PendingEmailSummary(BaseModel):
    gmail_id: str
    sender: str
    sender_kind: SenderKind | None = Field(
        description="payment: a payment notice not saved yet. store: a store "
        "receipt not attached to its payment yet. null: the user has not said "
        "what the sender sends."
    )
    received_at: datetime


class PendingSummaryOut(BaseModel):
    emails: list[PendingEmailSummary] = Field(
        description="Pending emails, oldest first, without their content: read "
        "them with list_pending_emails to handle them."
    )
    remaining_emails: int = Field(description="Pending emails not included here.")
    expenses_without_category: int
    expenses_without_description: int
