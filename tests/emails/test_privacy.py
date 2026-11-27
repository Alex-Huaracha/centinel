import pytest

from centinel.emails.parsing import email_to_text
from centinel.emails.privacy import redact
from tests.emails.test_parsing import YAPE_EML

# Invented data, written as stores write it.
TERMS = ["Juan", "Pérez Quispe", "Arequipa 1234", "Dpto 402"]


def test_listed_terms_are_hidden_however_they_are_written():
    text = "Hola JUAN,\nPEREZ QUISPE\nAv. Arequipa  1234\nDPTO. 402\nLince, Lima"

    assert redact(text, TERMS) == (
        "Hola [private],\n[private]\nAv. [private]\n[private]\nLince, Lima"
    )


def test_a_term_split_across_lines_is_hidden():
    assert redact("Pérez\nQuispe", TERMS) == "[private]"


def test_terms_hide_whole_words_only():
    assert redact("Juana Quispe", TERMS) == "Juana Quispe"


def test_terms_without_letters_or_digits_are_skipped():
    assert redact("Total: S/ 10.00", ["", " ; ", "--"]) == "Total: S/ 10.00"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Celular: 984 123 456", "Celular: [phone]"),
        ("Celular: 984123456", "Celular: [phone]"),
        ("Tel: +51 1 4567890", "Tel: [phone]"),
        ("Call us at +1 415 555 0132", "Call us at [phone]"),
    ],
)
def test_phones_are_hidden(text: str, expected: str):
    assert redact(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Pedido #912345678",
        "Número de pedido: 912345678",
        "Número de pedido\n912345678",
        "Nro. de operación 00000001",
        "Order no. 912345678",
    ],
)
def test_order_and_operation_numbers_are_kept(text: str):
    assert redact(text) == text


def test_emails_are_hidden():
    assert redact("Correo: juan.perez+compras@mail.example") == "Correo: [email]"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("DNI: 71234567", "DNI: [document]"),
        ("D.N.I. N° 71234567", "D.N.I. N° [document]"),
        ("Documento de identidad 71234567", "Documento de identidad [document]"),
        # Without its label, 8 digits may be an order number.
        ("Código 71234567", "Código 71234567"),
    ],
)
def test_dni_is_hidden_after_its_label(text: str, expected: str):
    assert redact(text) == expected


def test_a_persons_ruc_is_hidden_and_a_companys_kept():
    assert redact("RUC 10712345678 / RUC 20512345678") == (
        "RUC [document] / RUC 20512345678"
    )


def test_full_card_numbers_are_hidden_and_masked_ones_kept():
    assert redact("Tarjeta 4111 1111 1111 1111 / Visa ****1234") == (
        "Tarjeta [card] / Visa ****1234"
    )


def test_long_numbers_that_are_not_cards_are_kept():
    assert redact("Operación 1234567890123") == "Operación 1234567890123"


def test_what_the_agent_needs_is_kept():
    _, text = email_to_text(YAPE_EML)

    assert redact(text, TERMS) == text


@pytest.mark.parametrize(
    "text",
    [
        "Estimada jane.doe.roe,",
        "Estimada jane.doe.r...,",
        "Nombre: JANE.DOE.ROE",
    ],
)
def test_the_users_own_username_is_hidden_even_cut_short(text: str):
    hidden = redact(text, own_addresses=["jane.doe.roe@mail.example"])

    assert "jane" not in hidden.lower()
    assert "[email]" in hidden


def test_other_words_that_share_a_shorter_start_are_kept():
    assert redact("Janet Doe", own_addresses=["jane.doe.roe@mail.example"]) == (
        "Janet Doe"
    )


def test_a_short_username_is_hidden_only_whole():
    own = ["ana@mail.example"]

    assert redact("Hola ana, Anabel", own_addresses=own) == "Hola [email], Anabel"


def test_a_long_username_is_hidden_whole_even_when_its_start_is_a_term():
    hidden = redact(
        "Estimada jane.doe.r...,",
        ["Jane"],
        own_addresses=["jane.doe.roe@mail.example"],
    )

    assert hidden == "Estimada [email],"


def test_a_short_username_that_is_a_term_is_told_as_a_name():
    assert redact("Hola Juan", ["Juan"], own_addresses=["juan@mail.example"]) == (
        "Hola [private]"
    )
