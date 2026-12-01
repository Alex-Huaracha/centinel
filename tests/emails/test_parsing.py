from pathlib import Path

from centinel.emails.parsing import (
    email_to_text,
    recipient_addresses,
    recipient_names,
)

# Invented email with the layout of a real Yape payment notice.
YAPE_EML = (Path(__file__).parent / "fixtures" / "yape.eml").read_bytes()


def _email(content_type: str, body: str) -> bytes:
    return (
        f"Subject: Test\r\nContent-Type: {content_type}; charset=utf-8\r\n\r\n{body}"
    ).encode()


def test_html_email_keeps_each_cell_on_its_own_line():
    subject, text = email_to_text(YAPE_EML)

    assert subject == "Constancia de pago"
    assert text.splitlines() == [
        "Monto",
        "S/ 20.00",
        "Fecha y hora",
        "27 oct. 2026 - 04:21 pm",
        "Nombre del beneficiario",
        "Edilberto Mac*",
        "Celular del beneficiario",
        "XXXXXXXXXXXX606",
        "Nro. de operación",
        "00000001",
    ]


def test_plain_text_is_preferred_and_tidied():
    _, text = email_to_text(
        _email("text/plain", "Total:   S/ 10.00\r\n\r\n\r\nGracias")
    )

    assert text == "Total: S/ 10.00\nGracias"


def test_invisible_characters_are_removed():
    # Zero-width joiners pad the preview line; zero-width spaces break links.
    padding = "\u200c " * 40
    _, text = email_to_text(
        _email("text/plain", f"{padding}\r\nVisita www\u200b.bank\u200b.example")
    )

    assert text == "Visita www.bank.example"


def test_links_are_removed():
    _, text = email_to_text(
        _email(
            "text/plain",
            "Ver pedido <https://shop.example/track?id=1&utm_source=mail>\r\n"
            "Ayuda: https://shop.example/help",
        )
    )

    assert text == "Ver pedido\nAyuda:"


def test_email_without_text_body_is_empty():
    _, text = email_to_text(_email("image/png", ""))

    assert text == ""


def _to(header: str) -> bytes:
    return f"To: {header}\r\nSubject: Test\r\n\r\nHola".encode()


def test_recipient_names_are_given_whole_and_word_by_word():
    assert recipient_names(_to("María de la Cruz <maria@mail.example>")) == [
        "María de la Cruz",
        "María",
        "Cruz",
    ]


def test_encoded_recipient_names_are_decoded():
    header = "=?utf-8?q?Jos=C3=A9_P=C3=A9rez?= <jose@mail.example>"

    assert recipient_names(_to(header))[0] == "José Pérez"


def test_recipients_without_a_name_give_none():
    assert recipient_names(_to("jose@mail.example")) == []
    assert recipient_names(_to('"jose@mail.example" <jose@mail.example>')) == []
    assert recipient_names(b"Subject: Test\r\n\r\nHola") == []


def test_recipient_addresses_are_the_users_own():
    raw = _to('Jane Roe <jane@mail.example>, "x" <x@mail.example>')

    assert recipient_addresses(raw) == ["jane@mail.example", "x@mail.example"]
