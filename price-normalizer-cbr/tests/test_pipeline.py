from __future__ import annotations

import os
import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from conftest import ROOT, SAMPLE_DIR
from openpyxl import Workbook, load_workbook

from price_normalizer.cli import main
from price_normalizer.excel_report import (
    SHEET_ISSUES,
    SHEET_PRICES,
    SHEET_SUMMARY,
    sanitize_cell,
)
from price_normalizer.normalize import deduplicate
from price_normalizer.pipeline import run_pipeline
from price_normalizer.reader import collect_input_files, read_all, read_price_file


def _issues_by_type(issues):
    counts: dict[str, int] = {}
    for i in issues:
        counts[i.issue_type] = counts.get(i.issue_type, 0) + 1
    return counts


# --- чтение ---------------------------------------------------------------- #


def test_collect_input_files_from_dir_and_list():
    files = collect_input_files([SAMPLE_DIR])
    assert [f.name for f in files] == ["supplier_a_cp1251.csv", "supplier_b_utf8.csv", "supplier_c.xlsx"]
    again = collect_input_files([SAMPLE_DIR / "supplier_c.xlsx", SAMPLE_DIR])
    assert len(again) == 3
    with pytest.raises(FileNotFoundError):
        collect_input_files([SAMPLE_DIR / "nope.csv"])


def test_read_supplier_a_cp1251():
    res = read_price_file(SAMPLE_DIR / "supplier_a_cp1251.csv")
    assert "cp1251" in res.file_info["supplier_a_cp1251.csv"]
    assert res.total_rows == 9
    skus = [r.sku for r in res.records]
    assert skus.count("KB-100") == 2
    kb = res.records[0]
    assert kb.price == Decimal("1250.50") and kb.currency == "RUB"
    assert kb.title == "Клавиатура механическая Keychron K2"
    assert {i.sku for i in res.issues} == {"WC-108", "PW-020"}
    assert all(i.issue_type == "invalid_price" for i in res.issues)
    ss = next(r for r in res.records if r.sku == "SS-512")
    assert ss.stock == "в наличии"


def test_read_supplier_b_utf8_bom():
    res = read_price_file(SAMPLE_DIR / "supplier_b_utf8.csv")
    assert "utf-8-sig" in res.file_info["supplier_b_utf8.csv"]
    by_sku = {r.sku: r for r in res.records}
    assert by_sku["KB-100"].currency == "USD" and by_sku["KB-100"].price == Decimal("12.99")
    assert by_sku["MS-200"].currency == "EUR" and by_sku["MS-200"].price == Decimal("9.50")
    assert by_sku["HD-510"].title == "Headphones Sony WH-CH520, black"
    assert by_sku["LP-777"].currency == "USD"  # валюта из символа в цене
    assert by_sku["HS-042"].price == Decimal("1250.00")
    assert [(i.sku, i.issue_type) for i in res.issues] == [("DK-115", "invalid_price")]


def test_read_supplier_c_xlsx():
    res = read_price_file(SAMPLE_DIR / "supplier_c.xlsx")
    by_sku = {r.sku: r for r in res.records}
    assert by_sku["CB-301"].currency == "CNY"
    assert by_sku["CH-900"].price_date == date(2026, 12, 22)  # серийный номер Excel
    assert by_sku["TB-808"].currency == "CNY"  # «юань»
    assert by_sku["JP-330"].currency == "JPY"
    assert by_sku["FX-001"].title.startswith("=HYPERLINK")
    types = {(i.issue_type, i.sku) for i in res.issues}
    assert ("missing_required", "") in types
    # «BTC» — синтаксически код валюты, но его нет в курсах ЦБ: отсеется на этапе пересчёта
    assert by_sku["XX-404"].currency == "BTC"


def test_missing_header_and_broken_file(tmp_path: Path):
    bad = tmp_path / "bad.csv"
    bad.write_text("foo,bar\n1,2\n", encoding="utf-8")
    res = read_price_file(bad)
    assert res.issues[0].issue_type == "missing_required"
    broken = tmp_path / "broken.xlsx"
    broken.write_bytes(b"not a zip")
    res2 = read_price_file(broken)
    assert res2.issues[0].issue_type == "file_error"


def test_tab_delimited_file(tmp_path: Path):
    p = tmp_path / "supplier_d.csv"
    p.write_text("Код\tТовар\tСтоимость\nD-1\tДеталь\t10,00\nD-2\tДеталь 2\t5\n", encoding="utf-8")
    res = read_price_file(p)
    assert "sep='TAB'" in res.file_info[p.name]
    assert [r.sku for r in res.records] == ["D-1", "D-2"]
    assert res.records[0].price == Decimal("10.00") and res.records[0].currency == "RUB"


def test_unknown_currency_reported_at_conversion(tmp_path: Path, rates_file: Path):
    p = tmp_path / "supplier_e.csv"
    p.write_text("Код;Товар;Стоимость;Валюта\nE-1;Деталь;10,00;XYZ\nE-2;Деталь 2;5;RUB\n", encoding="utf-8")
    res = run_pipeline([p], tmp_path / "e.xlsx", rates_file=rates_file)
    assert [(i.sku, i.issue_type) for i in res.issues] == [("E-1", "unknown_currency")]
    assert [r.sku for r in res.records] == ["E-2"]


# --- конвейер -------------------------------------------------------------- #


def test_pipeline_with_rates_file(rates_file: Path, tmp_path: Path):
    out = tmp_path / "out.xlsx"
    result = run_pipeline([SAMPLE_DIR], out, rates_file=rates_file, markup=Decimal(25))
    assert out.is_file()
    by_sku = {r.sku: r for r in result.records}
    assert len(result.records) == 12
    # JPY: номинал 100 → 0,52 ₽ за иену
    assert by_sku["JP-330"].price_rub == Decimal("1289.60")
    # CNY: в тестовых курсах номинал 10 → 12,5 ₽ за юань
    assert by_sku["CB-301"].price_rub == Decimal("181.25")
    assert by_sku["KB-100"].price_rub == Decimal("1039.20")  # 12.99 USD * 80
    assert by_sku["KB-100"].retail_rub == Decimal("1299.00")
    counts = _issues_by_type(result.issues)
    assert counts == {"invalid_price": 3, "missing_required": 1, "unknown_currency": 1, "duplicate": 10}


def test_dedupe_latest_strategy(rates_file: Path, tmp_path: Path):
    result = run_pipeline([SAMPLE_DIR], tmp_path / "latest.xlsx", rates_file=rates_file, dedupe="latest")
    by_sku = {r.sku: r for r in result.records}
    # CB-301: самая свежая дата — supplier_b 24.12.2026 (2,40 USD), а не минимальная цена supplier_c
    assert by_sku["CB-301"].source_file == "supplier_b_utf8.csv"
    assert by_sku["KB-100"].source_file == "supplier_b_utf8.csv"


def test_deduplicate_within_file_and_tie():
    from price_normalizer.reader import PriceRecord

    def rec(sku, rub, d, row):
        return PriceRecord(sku=sku, title="", supplier="s", source_file="f.csv", row_number=row,
                           price=Decimal(rub), currency="RUB", price_raw="", stock=None, price_date=d,
                           price_rub=Decimal(rub))

    records = [rec("A", "10", date(2026, 1, 1), 2), rec("A", "10", date(2026, 2, 1), 3),
               rec("B", "5", None, 4)]
    res = deduplicate(records, "lowest")
    assert [r.row_number for r in res.kept] == [3, 4]  # при равной цене — более свежая дата
    assert res.duplicates_removed == 1
    assert res.issues[0].issue_type == "duplicate"
    with pytest.raises(ValueError):
        deduplicate(records, "whatever")


def test_category_markup(rates_file: Path, tmp_path: Path):
    src = tmp_path / "cat.csv"
    src.write_text("Артикул;Наименование;Цена;Категория\nC-1;Товар;100;Аксессуары\nC-2;Товар;100;Прочее\n",
                   encoding="utf-8")
    res = run_pipeline([src], tmp_path / "cat.xlsx", rates_file=rates_file, markup=Decimal(25),
                       category_markup={"Аксессуары": Decimal(40)})
    by_sku = {r.sku: r for r in res.records}
    assert by_sku["C-1"].retail_rub == Decimal("140.00")
    assert by_sku["C-2"].retail_rub == Decimal("125.00")


# --- Excel ----------------------------------------------------------------- #


@pytest.mark.parametrize("value", ["=1+1", "+SUM(A1)", "-2+3", "@cmd", "\tx", "\rx"])
def test_sanitize_cell(value):
    assert sanitize_cell(value) == "'" + value


def test_sanitize_keeps_safe_values():
    assert sanitize_cell("Обычный текст") == "Обычный текст"
    assert sanitize_cell(12.5) == 12.5
    assert sanitize_cell(None) is None


def test_excel_output_structure_and_injection(rates_file: Path, tmp_path: Path):
    out = tmp_path / "report.xlsx"
    run_pipeline([SAMPLE_DIR], out, rates_file=rates_file)
    wb = load_workbook(out)
    assert wb.sheetnames == [SHEET_PRICES, SHEET_ISSUES, SHEET_SUMMARY]

    ws = wb[SHEET_PRICES]
    assert ws.freeze_panes == "A2"
    assert ws.auto_filter.ref.startswith("A1:L")
    assert ws["A1"].font.bold and ws["A1"].font.color.rgb.endswith("FFFFFF")
    assert "₽" in ws["H2"].number_format
    assert "%" in ws["I2"].number_format
    assert ws["A3"].fill.fgColor.rgb.endswith("EEF3F9")  # зебра
    assert ws.column_dimensions["B"].width > 15

    fx = next(row for row in ws.iter_rows(min_row=2) if row[0].value == "FX-001")
    assert fx[1].value.startswith("'=HYPERLINK")
    assert fx[1].data_type == "s"
    assert not any(c.data_type == "f" for row in ws.iter_rows() for c in row)

    issues = wb[SHEET_ISSUES]
    assert issues.freeze_panes == "A2" and issues.auto_filter.ref
    header = [c.value for c in issues[1]]
    assert header == ["Файл", "Строка", "Артикул", "Тип проблемы", "Описание", "Исходные данные"]
    types = {row[3].value for row in issues.iter_rows(min_row=2)}
    assert types == {"duplicate", "invalid_price", "unknown_currency", "missing_required"}

    summary = wb[SHEET_SUMMARY]
    values = {row[0].value: row[1].value for row in summary.iter_rows() if row[0].value}
    assert values["Файлов обработано"] == 3
    assert values["Строк во входных файлах"] == 27
    assert values["Дата курсов ЦБ РФ"] == "24.12.2026"
    jpy = next(row for row in summary.iter_rows(values_only=True) if row[0] == "JPY")
    assert jpy[2] == 100 and jpy[3] == 52 and jpy[4] == 0.52


def test_injection_in_issues_sheet(tmp_path: Path, rates_file: Path):
    src = tmp_path / "inj.csv"
    src.write_text('Артикул;Наименование;Цена\n=CMD;"@evil";abc\n', encoding="utf-8")
    out = tmp_path / "inj.xlsx"
    run_pipeline([src], out, rates_file=rates_file)
    ws = load_workbook(out)[SHEET_ISSUES]
    assert ws["C2"].value == "'=CMD"
    assert ws["F2"].value.startswith("'=CMD")


# --- CLI ------------------------------------------------------------------- #


def test_cli_end_to_end_sample_data(rates_file: Path, tmp_path: Path, capsys):
    out = tmp_path / "cli.xlsx"
    code = main([str(SAMPLE_DIR), "-o", str(out), "--rates-file", str(rates_file)])
    assert code == 0
    assert out.is_file()
    printed = capsys.readouterr().out
    assert "Позиций в сводном прайсе: 12" in printed


def test_cli_offline_rates_and_markup(tmp_path: Path):
    out = tmp_path / "offline.xlsx"
    code = main([str(SAMPLE_DIR / "supplier_c.xlsx"), "-o", str(out), "--offline-rates",
                 "--markup", "10", "--dedupe", "latest"])
    assert code == 0
    ws = load_workbook(out)[SHEET_PRICES]
    assert all(row[8].value == 10 for row in ws.iter_rows(min_row=2))


def test_cli_errors(tmp_path: Path, capsys):
    assert main([str(tmp_path / "missing"), "-o", str(tmp_path / "x.xlsx"), "--offline-rates"]) == 1
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main([str(empty), "-o", str(tmp_path / "x.xlsx"), "--offline-rates"]) == 1
    assert main([str(SAMPLE_DIR), "--offline-rates", "--rates-date", "2026/12/24",
                 "-o", str(tmp_path / "x.xlsx")]) == 2
    assert main([str(SAMPLE_DIR), "--offline-rates", "--category-markup", "broken",
                 "-o", str(tmp_path / "x.xlsx")]) == 2


def test_module_execution_offline(tmp_path: Path):
    out = tmp_path / "mod.xlsx"
    proc = subprocess.run(
        [sys.executable, "-m", "price_normalizer", str(SAMPLE_DIR), "-o", str(out), "--offline-rates"],
        cwd=ROOT, env={**os.environ, "PYTHONPATH": os.pathsep.join(
            [str(ROOT / "src"), *([os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else [])]
        )},
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert out.is_file()


def test_read_all_counts():
    res = read_all(collect_input_files([SAMPLE_DIR]))
    assert res.total_rows == 27
    assert len(res.files_processed) == 3


def test_xlsx_formula_price_is_rejected(tmp_path: Path):
    wb = Workbook()
    ws = wb.active
    ws.append(["SKU", "Name", "Price"])
    ws.append(["F-1", "Item", "=1+2"])
    p = tmp_path / "f.xlsx"
    wb.save(p)
    res = read_price_file(p)
    assert res.issues[0].issue_type == "invalid_price"
