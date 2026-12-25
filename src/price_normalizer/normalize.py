"""Пересчёт в рубли, наценка и дедупликация по артикулу."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from .cbr import RateTable
from .reader import ISSUE_DUPLICATE, ISSUE_UNKNOWN_CURRENCY, Issue, PriceRecord

DEDUPE_LOWEST = "lowest"
DEDUPE_LATEST = "latest"
DEDUPE_STRATEGIES = (DEDUPE_LOWEST, DEDUPE_LATEST)

TWO_PLACES = Decimal("0.01")


def money(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def convert_to_rub(
    records: list[PriceRecord],
    rates: RateTable,
    markup_percent: Decimal,
    category_markup: dict[str, Decimal] | None = None,
) -> tuple[list[PriceRecord], list[Issue]]:
    """Пересчитывает цены в рубли по курсу ЦБ и считает розничную цену с наценкой."""
    category_markup = {k.strip().lower(): v for k, v in (category_markup or {}).items()}
    ok: list[PriceRecord] = []
    issues: list[Issue] = []
    for rec in records:
        rate = rates.rate_for(rec.currency)
        if rate is None:
            issues.append(
                Issue(rec.source_file, rec.row_number, rec.sku, ISSUE_UNKNOWN_CURRENCY,
                      f"валюта {rec.currency} отсутствует в курсах ЦБ РФ", rec.raw)
            )
            continue
        markup = category_markup.get(rec.category.strip().lower(), markup_percent)
        rec.rate = rate
        rec.price_rub = money(rec.price * rate)
        rec.markup_percent = markup
        rec.retail_rub = money(rec.price_rub * (Decimal(1) + markup / Decimal(100)))
        ok.append(rec)
    return ok, issues


@dataclass
class DedupeResult:
    kept: list[PriceRecord] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    duplicates_removed: int = 0


def _fmt_date(d: date | None) -> str:
    return d.strftime("%d.%m.%Y") if d else "без даты"


def _describe(rec: PriceRecord) -> str:
    return (f"{rec.source_file}, строка {rec.row_number}: {rec.price} {rec.currency} "
            f"= {rec.price_rub} ₽, дата {_fmt_date(rec.price_date)}")


def deduplicate(records: list[PriceRecord], strategy: str = DEDUPE_LOWEST) -> DedupeResult:
    """Оставляет по одному предложению на артикул; все отброшенные дубли пишутся в issues.

    * ``lowest`` — минимальная закупочная цена в рублях (при равенстве — более свежая дата);
    * ``latest`` — самая свежая дата прайса (при равенстве или без дат — минимальная цена).
    """
    if strategy not in DEDUPE_STRATEGIES:
        raise ValueError(f"неизвестная стратегия дедупликации: {strategy}")

    groups: dict[str, list[PriceRecord]] = defaultdict(list)
    order: list[str] = []
    for rec in records:
        if rec.sku not in groups:
            order.append(rec.sku)
        groups[rec.sku].append(rec)

    result = DedupeResult()
    for sku in order:
        group = groups[sku]
        if len(group) == 1:
            result.kept.append(group[0])
            continue
        if strategy == DEDUPE_LOWEST:
            def key(r: PriceRecord) -> tuple:
                return (r.price_rub, -(r.price_date.toordinal() if r.price_date else 0))
        else:
            def key(r: PriceRecord) -> tuple:
                return (-(r.price_date.toordinal() if r.price_date else 0), r.price_rub)
        ranked = sorted(group, key=key)
        winner = ranked[0]
        result.kept.append(winner)
        strategy_text = ("оставлена минимальная цена в рублях" if strategy == DEDUPE_LOWEST
                         else "оставлена самая свежая дата")
        for loser in ranked[1:]:
            result.duplicates_removed += 1
            result.issues.append(
                Issue(
                    loser.source_file,
                    loser.row_number,
                    sku,
                    ISSUE_DUPLICATE,
                    f"дубль артикула ({strategy_text}): отброшено [{_describe(loser)}]; "
                    f"оставлено [{_describe(winner)}]",
                    loser.raw,
                )
            )
    return result
