"""Чтение прайсов поставщиков из CSV и XLSX и превращение их в нормализованные записи."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from .parsing import (
    PriceError,
    find_header_row,
    map_columns,
    normalize_currency,
    parse_date,
    parse_price,
    parse_stock,
    read_csv_rows,
)

log = logging.getLogger(__name__)

SUPPORTED_SUFFIXES = (".csv", ".txt", ".xlsx", ".xlsm")

ISSUE_DUPLICATE = "duplicate"
ISSUE_INVALID_PRICE = "invalid_price"
ISSUE_UNKNOWN_CURRENCY = "unknown_currency"
ISSUE_MISSING_REQUIRED = "missing_required"
ISSUE_FILE_ERROR = "file_error"


@dataclass
class Issue:
    source_file: str
    row_number: int | None
    sku: str
    issue_type: str
    details: str
    raw: str = ""


@dataclass
class PriceRecord:
    sku: str
    title: str
    supplier: str
    source_file: str
    row_number: int
    price: Decimal
    currency: str
    price_raw: str
    stock: int | float | str | None
    price_date: date | None
    category: str = ""
    rate: Decimal = Decimal(1)
    price_rub: Decimal = Decimal(0)
    markup_percent: Decimal = Decimal(0)
    retail_rub: Decimal = Decimal(0)
    raw: str = ""


@dataclass
class ReadResult:
    records: list[PriceRecord] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    files_processed: list[str] = field(default_factory=list)
    file_info: dict[str, str] = field(default_factory=dict)
    total_rows: int = 0


def collect_input_files(inputs: list[str | Path]) -> list[Path]:
    """Раскрывает список путей: каталоги обходятся, файлы берутся как есть."""
    found: list[Path] = []
    for item in inputs:
        path = Path(item)
        if path.is_dir():
            found.extend(
                sorted(
                    p for p in path.iterdir()
                    if p.is_file()
                    and p.suffix.lower() in SUPPORTED_SUFFIXES
                    and not p.name.startswith("~$")
                )
            )
        elif path.is_file():
            found.append(path)
        else:
            raise FileNotFoundError(f"Путь не найден: {path}")
    # Убираем повторы, сохраняя порядок.
    unique: list[Path] = []
    seen: set[Path] = set()
    for p in found:
        resolved = p.resolve()
        if resolved not in seen:
            seen.add(resolved)
            unique.append(p)
    return unique


def _load_rows(path: Path) -> tuple[list[list[object]], str]:
    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        wb = load_workbook(path, read_only=True, data_only=False)
        try:
            ws = wb.worksheets[0]
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
        finally:
            wb.close()
        return rows, "xlsx"
    rows, encoding, delimiter = read_csv_rows(path.read_bytes())
    delim_name = {"\t": "TAB"}.get(delimiter, delimiter)
    return [list(r) for r in rows], f"{encoding}, sep='{delim_name}'"


def _cell(row: list[object], mapping: dict[str, int], key: str) -> object:
    idx = mapping.get(key)
    if idx is None or idx >= len(row):
        return None
    return row[idx]


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).replace("\xa0", " ").strip()


def _raw_snippet(row: list[object], limit: int = 200) -> str:
    text = " | ".join(_text(c) for c in row if _text(c))
    return text if len(text) <= limit else text[: limit - 1] + "…"


def normalize_sku(value: object) -> str:
    return _text(value).upper()


def read_price_file(path: Path, default_currency: str = "RUB") -> ReadResult:
    """Читает один прайс и возвращает валидные записи + список проблем."""
    result = ReadResult()
    name = path.name
    try:
        rows, info = _load_rows(path)
    except Exception as exc:  # noqa: BLE001 - любой битый файл не должен ронять весь прогон
        result.issues.append(Issue(name, None, "", ISSUE_FILE_ERROR, f"не удалось прочитать файл: {exc}"))
        return result

    header_idx = find_header_row(rows)
    if header_idx is None:
        result.issues.append(
            Issue(name, None, "", ISSUE_MISSING_REQUIRED, "не найдена строка заголовков с артикулом и ценой")
        )
        result.files_processed.append(name)
        result.file_info[name] = info
        return result

    mapping = map_columns(list(rows[header_idx]))
    result.files_processed.append(name)
    result.file_info[name] = info
    supplier_default = path.stem

    for offset, row in enumerate(rows[header_idx + 1 :], start=header_idx + 2):
        row = list(row)
        if not any(_text(c) for c in row):
            continue
        result.total_rows += 1
        raw = _raw_snippet(row)
        sku = normalize_sku(_cell(row, mapping, "sku"))
        title = _text(_cell(row, mapping, "title"))
        supplier = _text(_cell(row, mapping, "supplier")) or supplier_default

        if not sku:
            result.issues.append(
                Issue(name, offset, "", ISSUE_MISSING_REQUIRED, "не указан артикул (SKU)", raw)
            )
            continue

        price_cell = _cell(row, mapping, "price")
        try:
            parsed = parse_price(price_cell)
        except PriceError as exc:
            result.issues.append(Issue(name, offset, sku, ISSUE_INVALID_PRICE, str(exc), raw))
            continue

        currency_cell = _cell(row, mapping, "currency")
        currency_text = _text(currency_cell)
        column_currency = normalize_currency(currency_cell)
        if currency_text and column_currency is None:
            result.issues.append(
                Issue(name, offset, sku, ISSUE_UNKNOWN_CURRENCY,
                      f"нераспознанная валюта в колонке: «{currency_text}»", raw)
            )
            continue
        if parsed.unknown_currency and not column_currency and not parsed.currency:
            result.issues.append(
                Issue(name, offset, sku, ISSUE_UNKNOWN_CURRENCY,
                      f"нераспознанная валюта в цене: «{parsed.unknown_currency}»", raw)
            )
            continue
        currency = column_currency or parsed.currency or default_currency
        if column_currency and parsed.currency and column_currency != parsed.currency:
            log.info("%s:%s валюта в колонке (%s) отличается от валюты в цене (%s), взята колонка",
                     name, offset, column_currency, parsed.currency)

        date_cell = _cell(row, mapping, "date")
        price_date = parse_date(date_cell)
        result.records.append(
            PriceRecord(
                sku=sku,
                title=title,
                supplier=supplier,
                source_file=name,
                row_number=offset,
                price=parsed.amount,
                currency=currency,
                price_raw=_text(price_cell),
                stock=parse_stock(_cell(row, mapping, "stock")),
                price_date=price_date,
                category=_text(_cell(row, mapping, "category")),
                raw=raw,
            )
        )
    return result


def read_all(paths: list[Path], default_currency: str = "RUB") -> ReadResult:
    combined = ReadResult()
    for path in paths:
        part = read_price_file(path, default_currency=default_currency)
        combined.records.extend(part.records)
        combined.issues.extend(part.issues)
        combined.files_processed.extend(part.files_processed)
        combined.file_info.update(part.file_info)
        combined.total_rows += part.total_rows
    return combined
