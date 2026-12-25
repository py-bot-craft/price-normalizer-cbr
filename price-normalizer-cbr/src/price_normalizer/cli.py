"""Командная строка: python -m price_normalizer sample_data/ -o sample_merged_price.xlsx."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import __version__
from .cbr import CBRError
from .normalize import DEDUPE_STRATEGIES
from .pipeline import run_pipeline


def _decimal(value: str) -> Decimal:
    try:
        return Decimal(value.replace(",", "."))
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError(f"ожидалось число, получено «{value}»") from exc


def parse_category_markup(items: list[str] | None) -> dict[str, Decimal]:
    result: dict[str, Decimal] = {}
    for item in items or []:
        if "=" not in item:
            raise argparse.ArgumentTypeError(f"ожидался формат КАТЕГОРИЯ=ПРОЦЕНТ, получено «{item}»")
        name, _, pct = item.partition("=")
        result[name.strip()] = _decimal(pct.strip())
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="price_normalizer",
        description="Сводит «грязные» прайсы поставщиков (CSV/XLSX) в один оформленный Excel "
                    "с пересчётом в рубли по курсу ЦБ РФ и наценкой.",
    )
    parser.add_argument("inputs", nargs="*", default=["sample_data"],
                        help="каталог с прайсами или список файлов (по умолчанию sample_data)")
    parser.add_argument("-o", "--output", default="merged_price.xlsx", help="итоговый .xlsx")
    parser.add_argument("--markup", type=_decimal, default=Decimal(25),
                        help="наценка в процентах (по умолчанию 25)")
    parser.add_argument("--category-markup", action="append", metavar="КАТЕГОРИЯ=ПРОЦЕНТ",
                        help="наценка для категории (колонка «Категория»), можно указать несколько раз")
    parser.add_argument("--dedupe", choices=DEDUPE_STRATEGIES, default="lowest",
                        help="стратегия дублей: lowest — минимальная цена в ₽, latest — самая свежая дата")
    parser.add_argument("--rates-file", help="локальный XML/JSON с курсами ЦБ РФ вместо сети")
    parser.add_argument("--offline-rates", action="store_true",
                        help="не ходить в сеть, использовать встроенный снимок курсов ЦБ РФ")
    parser.add_argument("--rates-date", help="дата курсов ЦБ в формате ДД.ММ.ГГГГ (по умолчанию последние)")
    parser.add_argument("--cache-dir", default=".cache/cbr", help="каталог кэша курсов ('' — без кэша)")
    parser.add_argument("--timeout", type=float, default=10.0, help="таймаут запроса к ЦБ, сек")
    parser.add_argument("--retries", type=int, default=3, help="число попыток запроса к ЦБ")
    parser.add_argument("--default-currency", default="RUB",
                        help="валюта, если она не указана ни в колонке, ни в цене")
    parser.add_argument("-v", "--verbose", action="store_true", help="подробный лог")
    parser.add_argument("--version", action="version", version=__version__)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    rates_date = None
    if args.rates_date:
        try:
            rates_date = datetime.strptime(args.rates_date, "%d.%m.%Y").date()
        except ValueError:
            print(f"Ошибка: --rates-date должен быть в формате ДД.ММ.ГГГГ, получено {args.rates_date}",
                  file=sys.stderr)
            return 2
    try:
        category_markup = parse_category_markup(args.category_markup)
    except argparse.ArgumentTypeError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2

    inputs = args.inputs or ["sample_data"]
    try:
        result = run_pipeline(
            inputs,
            args.output,
            markup=args.markup,
            category_markup=category_markup,
            dedupe=args.dedupe,
            rates_file=args.rates_file,
            offline=args.offline_rates,
            rates_date=rates_date,
            cache_dir=args.cache_dir or None,
            timeout=args.timeout,
            retries=args.retries,
            default_currency=args.default_currency.upper(),
        )
    except (FileNotFoundError, CBRError, ValueError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1

    s = result.stats
    print(f"Готово: {Path(result.output)}")
    print(f"  Файлов обработано: {s['Файлов обработано']} ({s['Файлы']})")
    print(f"  Строк во входных файлах: {s['Строк во входных файлах']}")
    print(f"  Позиций в сводном прайсе: {s['Позиций в сводном прайсе']}")
    print(f"  Дублей отброшено: {s['Дублей объединено/отброшено']}")
    print(f"  Строк пропущено из-за ошибок: {s['Строк пропущено из-за ошибок']}")
    print(f"  Курсы: {s['Источник курсов']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
