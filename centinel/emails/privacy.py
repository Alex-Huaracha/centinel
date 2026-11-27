"""Hide personal data in an email's text before the agent reads it.

Receipts often carry the buyer's name, address, phone and document number. The
agent needs none of them to register an expense, so they are replaced by
placeholders such as [phone] before the text leaves Centinel.

Data with a fixed shape (emails, phones, cards, document numbers) is found by
its shape. Names and addresses have none: the user's name and username are
taken from the email's To header, and the user may list their address in
PRIVATE_TERMS. One of someone else is not found.
"""

import re
import unicodedata
from collections.abc import Sequence
from functools import lru_cache

import phonenumbers

PRIVATE = "[private]"
EMAIL = "[email]"
DOCUMENT = "[document]"
CARD = "[card]"
PHONE = "[phone]"

# Unlisted numbers are read as Peruvian ones.
PHONE_REGION = "PE"
# How many first characters of the user's own username make a cut one theirs.
USERNAME_PREFIX = 6

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# A DNI is 8 bare digits, like many order and operation numbers, so it is only
# taken as one after its label.
_DNI = re.compile(
    r"(?P<label>\b(?:D\.?\s?N\.?\s?I\.?|documento(?: de identidad)?|doc\.)"
    r"\s*(?:n[°º.]?|nro\.?|#)?\s*:?\s*)\d{8}(?!\d)",
    re.IGNORECASE,
)
# The RUC of a person starts with 10 and holds their DNI; a company's, with 20.
_PERSONAL_RUC = re.compile(r"(?<!\d)10\d{9}(?!\d)")
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
# Order and operation numbers can look like a mobile number (9 digits starting
# with 9); a number right after one of these labels is kept.
_ORDER_LABEL = re.compile(
    r"(?:#|\b(?:pedido|orden|order|operaci[oó]n|transacci[oó]n|ticket|boleta|"
    r"factura|invoice|n[°º]|nro\.?|no\.))\s*:?\s*$",
    re.IGNORECASE,
)

# Letters a term may be written with, or without, an accent.
_ACCENTED = {
    "a": "aáàäâ",
    "e": "eéèëê",
    "i": "iíìïî",
    "o": "oóòöô",
    "u": "uúùüû",
    "n": "nñ",
    "c": "cç",
}


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(char for char in decomposed if unicodedata.category(char) != "Mn")


def _term_pattern(term: str) -> str | None:
    """Regex for a term written with any case, accents and punctuation.

    "Dpto. 402" matches "DPTO 402" and "dpto.402"; the words may also be split
    across lines, as an address in an HTML table is.
    """
    words = re.findall(r"[^\W_]+", _strip_accents(term).lower())
    if not words:
        return None
    letters = (
        "".join(
            f"[{_ACCENTED[char]}]" if char in _ACCENTED else re.escape(char)
            for char in word
        )
        for word in words
    )
    # Whole words only: "Juan" does not hide "Juana".
    return r"(?<![^\W_])" + r"[\W_]*".join(letters) + r"(?![^\W_])"


@lru_cache
def _terms_regex(terms: tuple[str, ...]) -> re.Pattern[str] | None:
    patterns = [pattern for term in terms if (pattern := _term_pattern(term))]
    if not patterns:
        return None
    # Longest first, so "Pérez Quispe" wins over "Pérez".
    patterns.sort(key=len, reverse=True)
    return re.compile("|".join(patterns), re.IGNORECASE)


def _passes_luhn(digits: str) -> bool:
    total = 0
    for position, char in enumerate(reversed(digits)):
        digit = int(char)
        if position % 2:
            digit = digit * 2 - 9 if digit > 4 else digit * 2
        total += digit
    return total % 10 == 0


def _hide_card(match: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", match.group())
    return CARD if _passes_luhn(digits) else match.group()


def _hide_phones(text: str) -> str:
    matches = [
        match
        for match in phonenumbers.PhoneNumberMatcher(text, PHONE_REGION)
        if not _ORDER_LABEL.search(text[: match.start])
    ]
    for match in reversed(matches):
        text = text[: match.start] + PHONE + text[match.end :]
    return text


def _any_of(patterns: list[str]) -> re.Pattern[str] | None:
    if not patterns:
        return None
    return re.compile(rf"(?<![\w.+-])(?:{'|'.join(patterns)})", re.IGNORECASE)


@lru_cache
def _usernames_regexes(
    addresses: tuple[str, ...],
) -> tuple[re.Pattern[str] | None, re.Pattern[str] | None]:
    """The user part of the user's own addresses: long ones, and short ones.

    Stores greet with it when they have no name ("Dear jane.doe.r..."). A long
    one is hidden even cut short, when it starts with its first USERNAME_PREFIX
    characters; a short one only whole, or it would hide other words.
    """
    long: list[str] = []
    short: list[str] = []
    for address in addresses:
        username = address.split("@")[0]
        if len(username) >= USERNAME_PREFIX:
            long.append(re.escape(username[:USERNAME_PREFIX]) + r"[\w.+-]*")
        elif len(username) >= 3:
            short.append(re.escape(username) + r"(?![\w+-])")
    return _any_of(long), _any_of(short)


def redact(
    text: str, private_terms: Sequence[str] = (), own_addresses: Sequence[str] = ()
) -> str:
    """The text with the user's listed terms and any personal data hidden.

    own_addresses are the user's email addresses: their user part is hidden as
    well, which stores may print on its own.
    """
    long_usernames, short_usernames = _usernames_regexes(tuple(own_addresses))
    text = unicodedata.normalize("NFC", text)
    text = _EMAIL.sub(EMAIL, text)
    # Before the terms, or a listed "Jane" would leave "[private].doe.r..." behind.
    if long_usernames:
        text = long_usernames.sub(EMAIL, text)
    if terms := _terms_regex(tuple(private_terms)):
        text = terms.sub(PRIVATE, text)
    # After them: a short username is often the user's name, better told as one.
    if short_usernames:
        text = short_usernames.sub(EMAIL, text)
    text = _DNI.sub(lambda match: match.group("label") + DOCUMENT, text)
    text = _PERSONAL_RUC.sub(DOCUMENT, text)
    text = _CARD.sub(_hide_card, text)
    return _hide_phones(text)
