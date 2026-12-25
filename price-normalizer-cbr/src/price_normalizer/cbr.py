"""Клиент официальных курсов валют ЦБ РФ (https://www.cbr.ru/scripts/XML_daily.asp)."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from importlib import resources
from pathlib import Path

import requests
from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException

log = logging.getLogger(__name__)

CBR_DAILY_URL = "https://www.cbr.ru/scripts/XML_daily.asp"
DEFAULT_TIMEOUT = 10.0
DEFAULT_RETRIES = 3
USER_AGENT = "demo2-price-normalizer-cbr/1.0 (+https://github.com; portfolio demo)"
MAX_RESPONSE_BYTES = 5 * 1024 * 1024


class CBRError(RuntimeError):
    """Не удалось получить или разобрать курсы ЦБ РФ."""


@dataclass
class RateTable:
    """Курсы ЦБ: рублей за 1 единицу валюты (номинал уже учтён)."""

    rate_date: date | None
    rates: dict[str, Decimal]
    nominals: dict[str, int] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)
    source: str = ""

    def rate_for(self, currency: str) -> Decimal | None:
        code = currency.upper()
        if code == "RUB":
            return Decimal(1)
        return self.rates.get(code)


def _to_decimal(text: str) -> Decimal:
    return Decimal(text.strip().replace("\xa0", "").replace(" ", "").replace(",", "."))


def parse_cbr_xml(data: bytes | str) -> RateTable:
    """Безопасно разбирает XML ЦБ РФ (через defusedxml — защита от XXE/«бомб»)."""
    raw = data.encode("utf-8") if isinstance(data, str) and not data.lstrip().startswith("<?xml") else data
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    try:
        root = SafeET.fromstring(raw)
    except (SafeET.ParseError, DefusedXmlException) as exc:
        raise CBRError(f"некорректный XML ЦБ РФ: {exc}") from exc
    if root.tag != "ValCurs":
        raise CBRError(f"неожиданный корневой элемент XML: {root.tag}")

    rate_date: date | None = None
    date_attr = root.get("Date")
    if date_attr:
        try:
            rate_date = datetime.strptime(date_attr, "%d.%m.%Y").date()
        except ValueError:
            rate_date = None

    rates: dict[str, Decimal] = {}
    nominals: dict[str, int] = {}
    names: dict[str, str] = {}
    for valute in root.findall("Valute"):
        code = (valute.findtext("CharCode") or "").strip().upper()
        value_text = valute.findtext("Value")
        nominal_text = (valute.findtext("Nominal") or "1").strip()
        if not code or not value_text:
            continue
        try:
            nominal = int(nominal_text)
            value = _to_decimal(value_text)
        except (ValueError, ArithmeticError):
            log.warning("Пропущена валюта %s: некорректные Nominal/Value", code)
            continue
        if nominal <= 0 or value <= 0:
            continue
        rates[code] = value / Decimal(nominal)
        nominals[code] = nominal
        names[code] = (valute.findtext("Name") or "").strip()
    if not rates:
        raise CBRError("в ответе ЦБ РФ нет ни одного курса")
    return RateTable(rate_date=rate_date, rates=rates, nominals=nominals, names=names)


def parse_cbr_json(data: bytes | str) -> RateTable:
    """Разбирает JSON-зеркало ЦБ РФ (https://www.cbr-xml-daily.ru/daily_json.js)."""
    try:
        payload = json.loads(data)
    except (ValueError, UnicodeDecodeError) as exc:
        raise CBRError(f"некорректный JSON курсов: {exc}") from exc
    rate_date = None
    if payload.get("Date"):
        try:
            rate_date = datetime.fromisoformat(str(payload["Date"])).date()
        except ValueError:
            rate_date = None
    rates: dict[str, Decimal] = {}
    nominals: dict[str, int] = {}
    names: dict[str, str] = {}
    for code, item in (payload.get("Valute") or {}).items():
        try:
            nominal = int(item.get("Nominal", 1))
            value = Decimal(str(item["Value"]))
        except (KeyError, ValueError, ArithmeticError):
            continue
        if nominal <= 0 or value <= 0:
            continue
        code = str(item.get("CharCode", code)).upper()
        rates[code] = value / Decimal(nominal)
        nominals[code] = nominal
        names[code] = str(item.get("Name", ""))
    if not rates:
        raise CBRError("в JSON курсов нет ни одного курса")
    return RateTable(rate_date=rate_date, rates=rates, nominals=nominals, names=names)


def load_rates_file(path: str | Path) -> RateTable:
    """Загружает курсы из локального XML или JSON файла ЦБ РФ."""
    p = Path(path)
    data = p.read_bytes()
    is_json = p.suffix.lower() == ".json" or data.lstrip()[:1] == b"{"
    table = parse_cbr_json(data) if is_json else parse_cbr_xml(data)
    table.source = f"файл {p.name}"
    return table


def load_fallback_rates() -> RateTable:
    """Встроенный снимок курсов ЦБ РФ (для офлайн-режима и воспроизводимых прогонов)."""
    data = resources.files(__package__).joinpath("cbr_fallback.xml").read_bytes()
    table = parse_cbr_xml(data)
    stamp = table.rate_date.strftime("%d.%m.%Y") if table.rate_date else "?"
    table.source = f"встроенный офлайн-снимок ЦБ РФ от {stamp}"
    return table


class CBRClient:
    """HTTP-клиент ЦБ РФ с таймаутом, повторами и файловым кэшем."""

    def __init__(
        self,
        timeout: float = DEFAULT_TIMEOUT,
        retries: int = DEFAULT_RETRIES,
        cache_dir: str | Path | None = None,
        cache_ttl_hours: float = 12.0,
        session: requests.Session | None = None,
        backoff: float = 0.5,
        sleep=time.sleep,
    ) -> None:
        self.timeout = timeout
        self.retries = max(1, retries)
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.cache_ttl_hours = cache_ttl_hours
        self.session = session or requests.Session()
        self.backoff = backoff
        self.sleep = sleep

    def _cache_path(self, on_date: date | None) -> Path | None:
        if not self.cache_dir:
            return None
        key = on_date.strftime("%Y%m%d") if on_date else "latest"
        return self.cache_dir / f"cbr_daily_{key}.xml"

    def _read_cache(self, on_date: date | None) -> RateTable | None:
        path = self._cache_path(on_date)
        if path is None or not path.is_file():
            return None
        age_hours = (time.time() - path.stat().st_mtime) / 3600
        if on_date is None and age_hours > self.cache_ttl_hours:
            return None
        try:
            table = parse_cbr_xml(path.read_bytes())
        except CBRError:
            return None
        table.source = f"кэш ЦБ РФ ({path.name})"
        return table

    def _write_cache(self, on_date: date | None, data: bytes) -> None:
        path = self._cache_path(on_date)
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)

    def fetch(self, on_date: date | None = None) -> RateTable:
        """Получает курсы на дату (или последние опубликованные)."""
        cached = self._read_cache(on_date)
        if cached is not None:
            log.info("Курсы ЦБ взяты из кэша")
            return cached

        params = {"date_req": on_date.strftime("%d/%m/%Y")} if on_date else None
        last_error: Exception | None = None
        for attempt in range(1, self.retries + 1):
            try:
                response = self.session.get(
                    CBR_DAILY_URL,
                    params=params,
                    timeout=self.timeout,
                    headers={"User-Agent": USER_AGENT},
                )
                response.raise_for_status()
                data = response.content
                if len(data) > MAX_RESPONSE_BYTES:
                    raise CBRError("ответ ЦБ РФ слишком большой")
                table = parse_cbr_xml(data)
                self._write_cache(on_date, data)
                stamp = table.rate_date.strftime("%d.%m.%Y") if table.rate_date else "?"
                table.source = f"ЦБ РФ, XML_daily.asp (курсы на {stamp})"
                return table
            except (requests.RequestException, CBRError) as exc:
                last_error = exc
                log.warning("Попытка %s/%s получить курсы ЦБ не удалась: %s", attempt, self.retries, exc)
                if attempt < self.retries:
                    self.sleep(self.backoff * attempt)
        raise CBRError(f"не удалось получить курсы ЦБ РФ: {last_error}")


def get_rates(
    *,
    rates_file: str | Path | None = None,
    offline: bool = False,
    on_date: date | None = None,
    client: CBRClient | None = None,
    allow_fallback: bool = True,
) -> RateTable:
    """Единая точка получения курсов: файл → офлайн-снимок → сеть → фолбэк при ошибке сети."""
    if rates_file:
        return load_rates_file(rates_file)
    if offline:
        return load_fallback_rates()
    client = client or CBRClient()
    try:
        return client.fetch(on_date)
    except CBRError as exc:
        if not allow_fallback:
            raise
        log.warning("%s — используем встроенный офлайн-снимок курсов", exc)
        table = load_fallback_rates()
        table.source += " (сеть недоступна)"
        return table
