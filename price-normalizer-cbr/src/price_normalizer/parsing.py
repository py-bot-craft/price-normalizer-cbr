"""Разбор «грязных» значений: кодировки, разделители, колонки, цены, валюты, даты."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

# --------------------------------------------------------------------------- #
# Кодировки и разделители
# --------------------------------------------------------------------------- #


def decode_bytes(data: bytes) -> tuple[str, str]:
    """Декодирует байты CSV: UTF-8 (с BOM или без) либо Windows-1251.

    Возвращает пару ``(текст, имя_кодировки)``.
    """
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig"), "utf-8-sig"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16"), "utf-16"
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp1251"), "cp1251"
    except UnicodeDecodeError:
        return data.decode("cp1251", errors="replace"), "cp1251-replace"


_DELIMITERS = (";", ",", "\t", "|")


def detect_delimiter(text: str) -> str:
    """Определяет разделитель CSV по первым непустым строкам."""
    lines = [line for line in text.splitlines() if line.strip()][:10]
    if not lines:
        return ";"
    sample = "\n".join(lines)
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters="".join(_DELIMITERS))
        return dialect.delimiter
    except csv.Error:
        pass
    best, best_score = ";", -1
    for delim in _DELIMITERS:
        counts = [line.count(delim) for line in lines]
        score = min(counts)
        if score > best_score:
            best, best_score = delim, score
    return best


def read_csv_rows(data: bytes) -> tuple[list[list[str]], str, str]:
    """Читает CSV из байтов. Возвращает ``(строки, кодировка, разделитель)``."""
    text, encoding = decode_bytes(data)
    delimiter = detect_delimiter(text)
    rows = [list(row) for row in csv.reader(io.StringIO(text), delimiter=delimiter)]
    return rows, encoding, delimiter


# --------------------------------------------------------------------------- #
# Колонки
# --------------------------------------------------------------------------- #

COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "sku": (
        "артикул", "sku", "код", "код товара", "кодтовара", "арт", "арт.", "article",
        "item code", "product code", "part number", "partnumber", "vendor code", "id товара",
    ),
    "title": (
        "наименование", "товар", "название", "наименование товара", "name", "product",
        "product name", "title", "description", "описание", "item", "item name",
    ),
    "price": (
        "цена", "price", "стоимость", "цена закупки", "закупочная цена", "unit price",
        "цена за ед", "цена за ед.", "cost", "цена руб", "price per unit",
    ),
    "currency": ("валюта", "currency", "вал", "вал.", "curr", "cur", "код валюты"),
    "stock": (
        "остаток", "qty", "наличие", "количество", "кол-во", "кол во", "stock",
        "quantity", "available", "в наличии", "остатки",
    ),
    "date": (
        "дата", "обновлено", "price date", "date", "дата цены", "дата обновления",
        "updated", "update date", "last updated", "дата прайса",
    ),
    "supplier": ("поставщик", "supplier", "vendor"),
    "category": ("категория", "category", "группа", "раздел"),
}


def normalize_header(value: object) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\ufeff", "").replace("\xa0", " ").strip().lower().replace("ё", "е")
    text = re.sub(r"[\s_]+", " ", text)
    return text.strip(" :")


_ALIAS_LOOKUP: dict[str, str] = {
    normalize_header(alias): field for field, aliases in COLUMN_ALIASES.items() for alias in aliases
}


def map_columns(header: list[object]) -> dict[str, int]:
    """Сопоставляет заголовки файла с каноническими полями."""
    mapping: dict[str, int] = {}
    for idx, cell in enumerate(header):
        field = _ALIAS_LOOKUP.get(normalize_header(cell))
        if field and field not in mapping:
            mapping[field] = idx
    return mapping


def find_header_row(rows: list[list[object]], max_scan: int = 15) -> int | None:
    """Ищет строку заголовка (сверху прайса часто бывает «шапка» с названием фирмы)."""
    for idx, row in enumerate(rows[:max_scan]):
        mapping = map_columns(list(row))
        if "sku" in mapping and "price" in mapping:
            return idx
        if len(mapping) >= 3 and "price" in mapping:
            return idx
    return None


# --------------------------------------------------------------------------- #
# Валюты
# --------------------------------------------------------------------------- #

CURRENCY_ALIASES: dict[str, str] = {
    "rub": "RUB", "rur": "RUB", "руб": "RUB", "руб.": "RUB", "р": "RUB", "р.": "RUB",
    "₽": "RUB", "рублей": "RUB", "рубль": "RUB", "рубля": "RUB", "rubles": "RUB",
    "usd": "USD", "$": "USD", "us$": "USD", "долл": "USD", "долл.": "USD", "доллар": "USD",
    "долларов": "USD", "доллары": "USD",
    "eur": "EUR", "€": "EUR", "евро": "EUR",
    "cny": "CNY", "¥": "CNY", "юань": "CNY", "юаней": "CNY", "rmb": "CNY", "元": "CNY",
    "cnh": "CNY",
    "gbp": "GBP", "£": "GBP",
    "jpy": "JPY", "иен": "JPY", "йен": "JPY",
    "kzt": "KZT", "₸": "KZT", "тенге": "KZT",
    "byn": "BYN",
    "try": "TRY", "₺": "TRY",
    "aed": "AED", "chf": "CHF", "inr": "INR", "krw": "KRW", "hkd": "HKD", "pln": "PLN",
    "czk": "CZK", "sek": "SEK", "nok": "NOK", "dkk": "DKK", "cad": "CAD", "aud": "AUD",
    "uah": "UAH", "amd": "AMD", "gel": "GEL", "uzs": "UZS", "kgs": "KGS", "azn": "AZN",
}

_CURRENCY_TOKEN_RE = re.compile(r"(₽|\$|€|¥|£|₸|₺|元|[A-Za-zА-Яа-яЁё]{1,8}\.?)")
_PRICE_WORDS = {"от", "до", "цена", "from", "ок", "шт"}


def normalize_currency(value: object) -> str | None:
    """Приводит обозначение валюты к ISO-коду. ``None`` — пустое или нераспознанное значение."""
    if value is None:
        return None
    text = str(value).replace("\xa0", " ").strip().lower()
    if not text:
        return None
    if text in CURRENCY_ALIASES:
        return CURRENCY_ALIASES[text]
    stripped = text.strip(".")
    if stripped in CURRENCY_ALIASES:
        return CURRENCY_ALIASES[stripped]
    if re.fullmatch(r"[a-z]{3}", stripped):
        return stripped.upper()
    return None


def currency_from_price_text(text: str) -> tuple[str | None, str | None]:
    """Ищет валюту внутри строки цены. Возвращает ``(код | None, неизвестный_токен | None)``."""
    unknown: str | None = None
    for match in _CURRENCY_TOKEN_RE.finditer(text):
        token = match.group(1)
        if token.lower().rstrip(".") in _PRICE_WORDS:
            continue
        code = normalize_currency(token)
        if code:
            return code, None
        if token.isalpha() and len(token.rstrip(".")) >= 2:
            unknown = token
    return None, unknown


# --------------------------------------------------------------------------- #
# Цены
# --------------------------------------------------------------------------- #


class PriceError(ValueError):
    """Цена отсутствует, не число или некорректна."""


@dataclass(frozen=True)
class ParsedPrice:
    amount: Decimal
    currency: str | None
    unknown_currency: str | None = None


_SPACES_RE = re.compile(r"[\s\u00a0\u202f\u2009']")


def parse_number(text: str) -> Decimal:
    """Разбирает число с пробелами-разделителями тысяч, запятой или точкой."""
    cleaned = _SPACES_RE.sub("", text)
    cleaned = re.sub(r"[^0-9.,+\-]", "", cleaned)
    if not cleaned or not re.search(r"\d", cleaned):
        raise PriceError(f"не удалось найти число в «{text.strip()}»")
    sign = ""
    if cleaned[0] in "+-":
        sign, cleaned = ("-" if cleaned[0] == "-" else ""), cleaned[1:]
    if "-" in cleaned or "+" in cleaned:
        raise PriceError(f"некорректное число «{text.strip()}»")

    last_dot, last_comma = cleaned.rfind("."), cleaned.rfind(",")
    if last_dot >= 0 and last_comma >= 0:
        dec_sep = "." if last_dot > last_comma else ","
        thou_sep = "," if dec_sep == "." else "."
        cleaned = cleaned.replace(thou_sep, "").replace(dec_sep, ".")
    elif last_dot >= 0 or last_comma >= 0:
        sep = "." if last_dot >= 0 else ","
        parts = cleaned.split(sep)
        if len(parts) > 2:
            if all(len(p) == 3 for p in parts[1:]):
                cleaned = "".join(parts)
            else:
                raise PriceError(f"некорректное число «{text.strip()}»")
        else:
            head, tail = parts
            if len(tail) == 3 and head not in ("", "0") and len(head) <= 3:
                # «1,250» / «1.250» — трактуем как разделитель тысяч
                cleaned = head + tail
            else:
                cleaned = f"{head or '0'}.{tail}"
    try:
        return Decimal(sign + cleaned)
    except InvalidOperation as exc:
        raise PriceError(f"некорректное число «{text.strip()}»") from exc


def parse_price(value: object) -> ParsedPrice:
    """Разбирает цену любого «грязного» вида: ``"1 250,50 ₽"``, ``"$12.99"``, ``"от 850 руб."``."""
    if value is None or isinstance(value, bool):
        raise PriceError("цена не указана")
    if isinstance(value, (int, float, Decimal)):
        amount = Decimal(str(value))
        if not amount.is_finite():
            raise PriceError("цена не является конечным числом")
        if amount <= 0:
            raise PriceError(f"цена должна быть больше нуля ({amount})")
        return ParsedPrice(amount=amount, currency=None)
    text = str(value).replace("\xa0", " ").strip()
    if not text:
        raise PriceError("цена не указана")
    if text.startswith("="):
        raise PriceError(f"цена задана формулой «{text[:40]}»")
    currency, unknown = currency_from_price_text(text)
    numeric = _CURRENCY_TOKEN_RE.sub(
        lambda m: "" if not any(ch.isdigit() for ch in m.group(1)) else m.group(1), text
    )
    amount = parse_number(numeric)
    if amount <= 0:
        raise PriceError(f"цена должна быть больше нуля ({text})")
    return ParsedPrice(amount=amount, currency=currency, unknown_currency=unknown)


# --------------------------------------------------------------------------- #
# Даты
# --------------------------------------------------------------------------- #

_DATE_FORMATS = (
    "%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y", "%d.%m.%y", "%d/%m/%y", "%Y.%m.%d", "%Y/%m/%d",
    "%d-%m-%Y", "%d-%m-%y", "%Y-%m-%d %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y %H:%M:%S",
)

_EXCEL_EPOCH = datetime(1899, 12, 30)


def parse_date(value: object) -> date | None:
    """Разбирает дату: ``24.12.2026``, ``2026-12-24``, ``24/12/26``, серийный номер Excel."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)):
        return _from_excel_serial(float(value))
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d{4,6}(\.0+)?", text):
        return _from_excel_serial(float(text))
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        pass
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _from_excel_serial(serial: float) -> date | None:
    if not 1 <= serial <= 2958465:  # 1900-01-01 .. 9999-12-31
        return None
    return (_EXCEL_EPOCH + timedelta(days=serial)).date()


def parse_stock(value: object) -> int | float | str | None:
    """Остаток: число, либо текст («в наличии», «под заказ»), либо ``None``."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if float(value).is_integer() else float(value)
    text = str(value).replace("\xa0", " ").strip()
    if not text:
        return None
    try:
        number = parse_number(text)
    except PriceError:
        return text
    return int(number) if number == number.to_integral_value() else float(number)
