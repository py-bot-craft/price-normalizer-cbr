"""Формирование оформленного итогового XLSX (openpyxl)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from .cbr import RateTable
from .reader import Issue, PriceRecord

SHEET_PRICES = "Сводный прайс"
SHEET_ISSUES = "Отчёт об ошибках и дублях"
SHEET_SUMMARY = "Сводка и курсы ЦБ"

HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
HEADER_FONT = Font(bold=True, color="FFFFFF")
ZEBRA_FILL = PatternFill("solid", fgColor="EEF3F9")
TITLE_FONT = Font(bold=True, size=13, color="1F4E78")
THIN = Side(style="thin", color="D0D7E2")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

RUB_FORMAT = '#,##0.00 "₽"'
RATE_FORMAT = "#,##0.0000"
PERCENT_FORMAT = '0.##"%"'
DATE_FORMAT = "DD.MM.YYYY"

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _is_formula_like(text: str) -> bool:
    return text.startswith(("=", "+", "-", "@", "\t", "\r", "\n")) or text.lstrip(
        " \t\r\n"
    ).startswith(("=", "+", "-", "@"))


def sanitize_cell(value: object) -> object:
    """Защита от formula injection: опасный префикс (в т.ч. после пробелов/переносов) экранируется."""
    if isinstance(value, str) and _is_formula_like(value):
        return "'" + value
    return value


def _set(ws: Worksheet, row: int, col: int, value: object, **kwargs) -> None:
    cell = ws.cell(row=row, column=col, value=sanitize_cell(value))
    if isinstance(value, str) and _is_formula_like(value):
        cell.data_type = "s"  # openpyxl иначе может счесть строку формулой
    for attr, val in kwargs.items():
        setattr(cell, attr, val)


def _write_header(ws: Worksheet, headers: list[str], row: int = 1) -> None:
    for col, title in enumerate(headers, start=1):
        cell = ws.cell(row=row, column=col, value=title)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = BORDER
    ws.row_dimensions[row].height = 32


def _autosize(ws: Worksheet, min_width: int = 9, max_width: int = 60) -> None:
    for col_cells in ws.columns:
        letter = get_column_letter(col_cells[0].column)
        longest = 0
        for cell in col_cells:
            if cell.value is None:
                continue
            text = str(cell.value)
            if isinstance(cell.value, (datetime, date)):
                text = "00.00.0000"
            elif isinstance(cell.value, (int, float, Decimal)):
                text = f"{float(cell.value):,.2f} ₽₽"
            longest = max(longest, max(len(part) for part in text.split("\n")))
        ws.column_dimensions[letter].width = max(min_width, min(max_width, longest + 3))


def _finish_table(ws: Worksheet, header_row: int, last_row: int, n_cols: int) -> None:
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
    ws.auto_filter.ref = f"A{header_row}:{get_column_letter(n_cols)}{max(last_row, header_row)}"
    for r in range(header_row + 1, last_row + 1):
        for c in range(1, n_cols + 1):
            cell = ws.cell(row=r, column=c)
            cell.border = BORDER
            if (r - header_row) % 2 == 0:
                cell.fill = ZEBRA_FILL


def _num(value: Decimal | float | None) -> float | int | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    return value


PRICE_HEADERS = [
    "Артикул", "Наименование", "Поставщик", "Исходный файл", "Цена исходная", "Валюта",
    "Курс ЦБ, ₽", "Закупочная цена, ₽", "Наценка, %", "Розничная цена, ₽", "Остаток", "Дата цены",
]


def build_prices_sheet(ws: Worksheet, records: list[PriceRecord]) -> None:
    _write_header(ws, PRICE_HEADERS)
    for i, rec in enumerate(records, start=2):
        _set(ws, i, 1, rec.sku)
        _set(ws, i, 2, rec.title)
        _set(ws, i, 3, rec.supplier)
        _set(ws, i, 4, rec.source_file)
        _set(ws, i, 5, _num(rec.price), number_format="#,##0.00")
        _set(ws, i, 6, rec.currency)
        _set(ws, i, 7, _num(rec.rate), number_format=RATE_FORMAT)
        _set(ws, i, 8, _num(rec.price_rub), number_format=RUB_FORMAT)
        _set(ws, i, 9, _num(rec.markup_percent), number_format=PERCENT_FORMAT)
        _set(ws, i, 10, _num(rec.retail_rub), number_format=RUB_FORMAT)
        _set(ws, i, 11, rec.stock)
        if rec.price_date:
            _set(ws, i, 12, rec.price_date, number_format=DATE_FORMAT)
    _finish_table(ws, 1, len(records) + 1, len(PRICE_HEADERS))
    _autosize(ws)


ISSUE_HEADERS = ["Файл", "Строка", "Артикул", "Тип проблемы", "Описание", "Исходные данные"]


def build_issues_sheet(ws: Worksheet, issues: list[Issue]) -> None:
    _write_header(ws, ISSUE_HEADERS)
    for i, issue in enumerate(issues, start=2):
        _set(ws, i, 1, issue.source_file)
        _set(ws, i, 2, issue.row_number)
        _set(ws, i, 3, issue.sku)
        _set(ws, i, 4, issue.issue_type)
        _set(ws, i, 5, issue.details)
        _set(ws, i, 6, issue.raw)
        ws.cell(row=i, column=5).alignment = Alignment(wrap_text=True, vertical="top")
    _finish_table(ws, 1, len(issues) + 1, len(ISSUE_HEADERS))
    _autosize(ws, max_width=80)
    ws.column_dimensions["E"].width = 80


def build_summary_sheet(
    ws: Worksheet,
    stats: dict[str, object],
    rates: RateTable,
    used_currencies: list[str],
) -> None:
    ws["A1"] = "Сводка обработки прайсов"
    ws["A1"].font = TITLE_FONT
    row = 3
    for label, value in stats.items():
        ws.cell(row=row, column=1, value=label).font = Font(bold=True)
        _set(ws, row, 2, value)
        row += 1

    row += 1
    ws.cell(row=row, column=1, value="Курсы ЦБ РФ, использованные при пересчёте").font = TITLE_FONT
    row += 1
    header_row = row
    headers = ["Валюта", "Название", "Номинал", "Курс за номинал, ₽", "Курс за 1 ед., ₽"]
    _write_header(ws, headers, row=header_row)
    row += 1
    for code in used_currencies:
        if code == "RUB":
            values: list[object] = ["RUB", "Российский рубль", 1, 1.0, 1.0]
        else:
            nominal = rates.nominals.get(code, 1)
            per_unit = rates.rates.get(code)
            values = [
                code,
                rates.names.get(code, ""),
                nominal,
                _num(per_unit * nominal) if per_unit is not None else None,
                _num(per_unit),
            ]
        for col, val in enumerate(values, start=1):
            _set(ws, row, col, val)
        ws.cell(row=row, column=4).number_format = RATE_FORMAT
        ws.cell(row=row, column=5).number_format = RATE_FORMAT
        row += 1
    last = row - 1
    for r in range(header_row + 1, last + 1):
        for c in range(1, len(headers) + 1):
            ws.cell(row=r, column=c).border = BORDER
            if (r - header_row) % 2 == 0:
                ws.cell(row=r, column=c).fill = ZEBRA_FILL
    ws.freeze_panes = "A2"
    _autosize(ws, max_width=70)
    ws.column_dimensions["B"].width = max(ws.column_dimensions["B"].width or 0, 34)


def write_report(
    output: str | Path,
    records: list[PriceRecord],
    issues: list[Issue],
    stats: dict[str, object],
    rates: RateTable,
    used_currencies: list[str],
) -> Path:
    wb = Workbook()
    ws_prices = wb.active
    ws_prices.title = SHEET_PRICES
    build_prices_sheet(ws_prices, records)
    build_issues_sheet(wb.create_sheet(SHEET_ISSUES), issues)
    build_summary_sheet(wb.create_sheet(SHEET_SUMMARY), stats, rates, used_currencies)
    out = Path(output)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    return out
