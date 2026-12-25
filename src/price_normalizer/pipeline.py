"""Сквозной конвейер: чтение → курсы ЦБ → пересчёт → дедупликация → Excel."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from .cbr import CBRClient, RateTable, get_rates
from .excel_report import write_report
from .normalize import DEDUPE_LOWEST, convert_to_rub, deduplicate
from .reader import Issue, PriceRecord, collect_input_files, read_all


@dataclass
class PipelineResult:
    output: Path
    records: list[PriceRecord]
    issues: list[Issue]
    stats: dict[str, object]
    rates: RateTable
    files: list[Path] = field(default_factory=list)


def run_pipeline(
    inputs: list[str | Path],
    output: str | Path,
    *,
    markup: Decimal = Decimal(25),
    category_markup: dict[str, Decimal] | None = None,
    dedupe: str = DEDUPE_LOWEST,
    rates_file: str | Path | None = None,
    offline: bool = False,
    rates_date: date | None = None,
    cache_dir: str | Path | None = ".cache/cbr",
    timeout: float = 10.0,
    retries: int = 3,
    default_currency: str = "RUB",
    client: CBRClient | None = None,
) -> PipelineResult:
    files = collect_input_files(inputs)
    if not files:
        raise FileNotFoundError("не найдено ни одного файла .csv/.xlsx")

    read = read_all(files, default_currency=default_currency)
    if client is None and not rates_file and not offline:
        client = CBRClient(timeout=timeout, retries=retries, cache_dir=cache_dir)
    rates = get_rates(rates_file=rates_file, offline=offline, on_date=rates_date, client=client)

    converted, currency_issues = convert_to_rub(read.records, rates, markup, category_markup)
    deduped = deduplicate(converted, strategy=dedupe)
    issues = [*read.issues, *currency_issues, *deduped.issues]

    kept = sorted(deduped.kept, key=lambda r: r.sku)
    issue_counts = Counter(i.issue_type for i in issues)
    used_currencies = sorted({r.currency for r in converted}, key=lambda c: (c != "RUB", c))

    stats: dict[str, object] = {
        "Дата формирования": datetime.now().strftime("%d.%m.%Y %H:%M"),
        "Файлов обработано": len(read.files_processed),
        "Файлы": ", ".join(read.files_processed),
        "Строк во входных файлах": read.total_rows,
        "Валидных строк (после проверки цен и валют)": len(converted),
        "Позиций в сводном прайсе": len(kept),
        "Дублей объединено/отброшено": deduped.duplicates_removed,
        "Строк пропущено из-за ошибок": len(read.issues) + len(currency_issues),
        "  — invalid_price": issue_counts.get("invalid_price", 0),
        "  — unknown_currency": issue_counts.get("unknown_currency", 0),
        "  — missing_required": issue_counts.get("missing_required", 0),
        "  — file_error": issue_counts.get("file_error", 0),
        "Стратегия дедупликации": "минимальная цена в ₽" if dedupe == DEDUPE_LOWEST else "самая свежая дата",
        "Наценка по умолчанию, %": float(markup),
        "Наценка по категориям": ", ".join(f"{k}: {v}%" for k, v in (category_markup or {}).items()) or "—",
        "Дата курсов ЦБ РФ": rates.rate_date.strftime("%d.%m.%Y") if rates.rate_date else "—",
        "Источник курсов": rates.source,
    }

    out = write_report(output, kept, issues, stats, rates, used_currencies)
    return PipelineResult(output=out, records=kept, issues=issues, stats=stats, rates=rates, files=files)
