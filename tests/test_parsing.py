from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pytest

from price_normalizer.parsing import (
    PriceError,
    decode_bytes,
    detect_delimiter,
    find_header_row,
    map_columns,
    normalize_currency,
    parse_date,
    parse_price,
    parse_stock,
    read_csv_rows,
)

# --- кодировки ------------------------------------------------------------- #


def test_decode_cp1251():
    text, enc = decode_bytes("Артикул;Цена;1 250,50 руб.".encode("cp1251"))
    assert enc == "cp1251"
    assert text == "Артикул;Цена;1 250,50 руб."


def test_decode_utf8_without_bom():
    text, enc = decode_bytes("Артикул,Цена,₽".encode())
    assert (text, enc) == ("Артикул,Цена,₽", "utf-8")


def test_decode_utf8_with_bom():
    text, enc = decode_bytes(b"\xef\xbb\xbf" + b"SKU,Price")
    assert enc == "utf-8-sig"
    assert text == "SKU,Price"


# --- разделители ----------------------------------------------------------- #


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Артикул;Наименование;Цена\nA;Б;1", ";"),
        ("SKU,Name,Price\nA,B,1", ","),
        ("SKU\tName\tPrice\nA\tB\t1", "\t"),
        ('SKU,Name,Price\nA,"Keyboard, black",1', ","),
    ],
)
def test_detect_delimiter(text, expected):
    assert detect_delimiter(text) == expected


def test_read_csv_rows_cp1251_semicolon():
    data = "Артикул;Цена\nA-1;\"1 250,50 руб.\"".encode("cp1251")
    rows, enc, delim = read_csv_rows(data)
    assert enc == "cp1251" and delim == ";"
    assert rows[1] == ["A-1", "1 250,50 руб."]


# --- колонки --------------------------------------------------------------- #


@pytest.mark.parametrize(
    "header",
    [
        ["Артикул", "Наименование", "Цена", "Валюта", "Остаток", "Обновлено"],
        ["SKU", "Product Name", "Price", "Currency", "Qty", "Price Date"],
        ["Код товара", "Название", "Стоимость", "Вал.", "Наличие", "Дата"],
        ["Код", "Товар", "Цена закупки", "curr", "кол-во", "дата цены"],
        [" Article ", "TITLE", "Unit_Price", "CUR", "Stock", "Updated"],
    ],
)
def test_column_aliases(header):
    mapping = map_columns(header)
    assert mapping == {"sku": 0, "title": 1, "price": 2, "currency": 3, "stock": 4, "date": 5}


def test_find_header_row_skips_title_rows():
    rows = [["Прайс-лист ООО", "", ""], [], ["Артикул", "Наименование", "Цена"], ["A", "B", "1"]]
    assert find_header_row(rows) == 2
    assert find_header_row([["a", "b"], ["1", "2"]]) is None


# --- цены ------------------------------------------------------------------ #


@pytest.mark.parametrize(
    ("raw", "amount", "currency"),
    [
        ("1 250,50 ₽", "1250.50", "RUB"),
        ("1\u00a0250,50 руб.", "1250.50", "RUB"),
        ("$12.99", "12.99", "USD"),
        ("€ 9,50", "9.50", "EUR"),
        ("1200.00 RUB", "1200.00", "RUB"),
        ("15,5 USD", "15.5", "USD"),
        ("от 850 руб.", "850", "RUB"),
        ("18 990,00 руб.", "18990.00", "RUB"),
        ("$1,250.00", "1250.00", "USD"),
        ("1.234,56", "1234.56", None),
        ("1,234.56", "1234.56", None),
        ("¥ 2 480", "2480", "CNY"),
        ("199,90", "199.90", None),
        (19.99, "19.99", None),
        (118, "118", None),
        (Decimal("5.5"), "5.5", None),
    ],
)
def test_parse_price_ok(raw, amount, currency):
    parsed = parse_price(raw)
    assert parsed.amount == Decimal(amount)
    assert parsed.currency == currency


@pytest.mark.parametrize("raw", [None, "", "   ", "договорная", "price on request", "-450,00", "-350 ₽",
                                 "0", "0,00", "=A1*2", True])
def test_parse_price_invalid(raw):
    with pytest.raises(PriceError):
        parse_price(raw)


# --- валюты ---------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("₽", "RUB"), ("руб.", "RUB"), ("руб", "RUB"), ("RUR", "RUB"), ("rub", "RUB"),
        ("$", "USD"), ("USD", "USD"), ("€", "EUR"), ("евро", "EUR"),
        ("¥", "CNY"), ("CNY", "CNY"), ("юань", "CNY"), ("£", "GBP"), ("KZT", "KZT"),
        ("", None), (None, None),
    ],
)
def test_normalize_currency(raw, code):
    assert normalize_currency(raw) == code


def test_unknown_currency_token_in_price():
    # Трёхбуквенный код принимается как ISO-код; отсутствие в курсах ЦБ ловится позже
    parsed = parse_price("12,00 XYZ")
    assert parsed.currency == "XYZ"
    assert parse_price("12,00 xyz$").unknown_currency is None


# --- даты ------------------------------------------------------------------ #


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("24.12.2026", date(2026, 12, 24)),
        ("2026-12-24", date(2026, 12, 24)),
        ("24/12/26", date(2026, 12, 24)),
        ("24/12/2026", date(2026, 12, 24)),
        ("2026-12-24T10:30:00", date(2026, 12, 24)),
        (46380, date(2026, 12, 24)),
        (46380.0, date(2026, 12, 24)),
        ("46380", date(2026, 12, 24)),
        (datetime(2026, 12, 24, 12, 0), date(2026, 12, 24)),
        (date(2026, 12, 1), date(2026, 12, 1)),
    ],
)
def test_parse_date(raw, expected):
    assert parse_date(raw) == expected


@pytest.mark.parametrize("raw", [None, "", "вчера", "32.13.2026"])
def test_parse_date_invalid(raw):
    assert parse_date(raw) is None


def test_parse_stock():
    assert parse_stock("12") == 12
    assert parse_stock(3.0) == 3
    assert parse_stock("в наличии") == "в наличии"
    assert parse_stock("") is None
