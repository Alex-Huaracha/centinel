"""Turn a raw email into the plain text the agent reads."""

import re
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import getaddresses
from html.parser import HTMLParser

# Characters that show nothing: zero-width spaces and joiners pad the preview
# line of HTML emails, and some banks put them inside links so they are not
# clickable.
_INVISIBLE = re.compile("[\u00ad\u034f\u180e\u200b-\u200f\u2060-\u2064\ufeff]")
# The agent never follows a link, and tracking links are long.
_URL = re.compile(r"<?https?://\S+>?")

# Words of a name too common to hide on their own: "María de la Cruz" hides
# "María" and "Cruz", not every "de" of the email.
_NAME_PARTICLES = {"del", "las", "los", "san", "van", "von"}

# Tags that start a new line when the HTML is rendered, so table cells
# like "Monto" and "S/ 20.00" stay on separate lines.
_BLOCK_TAGS = {"br", "p", "div", "tr", "td", "th", "li", "h1", "h2", "h3", "table"}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in ("script", "style"):
            self._skipping += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skipping = max(0, self._skipping - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self.parts.append(data)


def _html_to_text(html: str) -> str:
    extractor = _TextExtractor()
    extractor.feed(html)
    return "".join(extractor.parts)


def _tidy(text: str) -> str:
    text = _URL.sub("", _INVISIBLE.sub("", text))
    lines = (" ".join(line.split()) for line in text.splitlines())
    return re.sub(r"\n{2,}", "\n", "\n".join(line for line in lines if line)).strip()


def _parse(raw: bytes) -> EmailMessage:
    message = message_from_bytes(raw, policy=policy.default)
    assert isinstance(message, EmailMessage)
    return message


def _recipients(raw: bytes) -> list[tuple[str, str]]:
    headers = [str(value) for value in _parse(raw).get_all("To", [])]
    return getaddresses(headers)


def recipient_addresses(raw: bytes) -> list[str]:
    """The addresses the email is sent to: the user's own."""
    return [address for _, address in _recipients(raw) if "@" in address]


def recipient_names(raw: bytes) -> list[str]:
    """The names the email is addressed to, whole and word by word.

    The user's own name as their email account spells it, which is the one
    stores greet them with and print on the shipping label.
    """
    names: list[str] = []
    for name, _ in _recipients(raw):
        name = name.strip()
        if not name or "@" in name:
            continue
        names.append(name)
        names.extend(
            word
            for word in re.findall(r"[^\W\d_]+", name)
            if len(word) > 2 and word.lower() not in _NAME_PARTICLES
        )
    return names


def email_to_text(raw: bytes) -> tuple[str, str]:
    """Subject and body of an email, as plain text without links."""
    message = _parse(raw)
    subject = _tidy(str(message.get("Subject", "")))

    body = message.get_body(preferencelist=("plain", "html"))
    if body is None:
        return subject, ""
    content = body.get_content()
    if body.get_content_subtype() == "html":
        content = _html_to_text(content)
    return subject, _tidy(content)
