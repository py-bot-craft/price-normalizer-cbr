from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import requests
from conftest import CBR_XML

from price_normalizer.cbr import (
    CBRClient,
    CBRError,
    get_rates,
    load_fallback_rates,
    load_rates_file,
    parse_cbr_json,
    parse_cbr_xml,
)


def test_parse_cbr_xml_nominal():
    table = parse_cbr_xml(CBR_XML)
    assert table.rate_date == date(2026, 12, 24)
    assert table.rates["USD"] == Decimal(80)
    assert table.rates["CNY"] == Decimal("12.5")  # 125 руб. за 10 юаней
    assert table.nominals["CNY"] == 10
    assert table.rates["JPY"] == Decimal("0.52")  # 52 руб. за 100 иен
    assert table.nominals["JPY"] == 100
    assert table.rate_for("RUB") == Decimal(1)
    assert table.rate_for("btc") is None


def test_parse_cbr_xml_invalid():
    with pytest.raises(CBRError):
        parse_cbr_xml(b"<not-xml")
    with pytest.raises(CBRError):
        parse_cbr_xml(b"<root/>")


def test_parse_cbr_xml_rejects_entities():
    bomb = (
        b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">]>'
        b'<ValCurs Date="24.12.2026">&lol;</ValCurs>'
    )
    with pytest.raises(CBRError):
        parse_cbr_xml(bomb)


def test_parse_cbr_json():
    payload = {"Date": "2026-12-24T11:30:00+03:00",
               "Valute": {"JPY": {"CharCode": "JPY", "Nominal": 100, "Value": 52.0, "Name": "Иен"}}}
    table = parse_cbr_json(json.dumps(payload))
    assert table.rates["JPY"] == Decimal("0.52")
    assert table.rate_date == date(2026, 12, 24)


def test_load_rates_file_and_fallback(rates_file: Path):
    assert load_rates_file(rates_file).rates["USD"] == Decimal(80)
    fallback = load_fallback_rates()
    assert {"USD", "EUR", "CNY", "JPY"} <= set(fallback.rates)
    assert "офлайн" in fallback.source


class FakeResponse:
    def __init__(self, content: bytes, status: int = 200):
        self.content = content
        self.status = status

    def raise_for_status(self):
        if self.status >= 400:
            raise requests.HTTPError(f"HTTP {self.status}")


class FakeSession:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def get(self, url, params=None, timeout=None, headers=None):
        self.calls.append({"url": url, "params": params, "timeout": timeout})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_client_retries_then_succeeds():
    session = FakeSession([requests.ConnectionError("down"), FakeResponse(b"oops"), FakeResponse(CBR_XML)])
    client = CBRClient(session=session, retries=3, timeout=7, sleep=lambda s: None)
    table = client.fetch()
    assert table.rates["USD"] == Decimal(80)
    assert len(session.calls) == 3
    assert session.calls[0]["timeout"] == 7
    assert session.calls[0]["url"].startswith("https://www.cbr.ru/")


def test_client_gives_up_after_retries():
    session = FakeSession([requests.Timeout("t")] * 2)
    client = CBRClient(session=session, retries=2, sleep=lambda s: None)
    with pytest.raises(CBRError):
        client.fetch()
    assert len(session.calls) == 2


def test_client_passes_date_param():
    session = FakeSession([FakeResponse(CBR_XML)])
    CBRClient(session=session).fetch(date(2026, 12, 20))
    assert session.calls[0]["params"] == {"date_req": "20/12/2026"}


def test_client_cache(tmp_path: Path):
    session = FakeSession([FakeResponse(CBR_XML)])
    client = CBRClient(session=session, cache_dir=tmp_path / "cache")
    client.fetch()
    assert (tmp_path / "cache" / "cbr_daily_latest.xml").is_file()
    second = CBRClient(session=FakeSession([]), cache_dir=tmp_path / "cache").fetch()
    assert second.rates["EUR"] == Decimal(90)
    assert second.source.startswith("кэш")


def test_get_rates_offline_and_fallback_on_network_error(rates_file: Path):
    assert get_rates(rates_file=rates_file).source.startswith("файл")
    assert "офлайн" in get_rates(offline=True).source
    failing = CBRClient(session=FakeSession([requests.ConnectionError("x")] * 3), sleep=lambda s: None)
    table = get_rates(client=failing)
    assert "сеть недоступна" in table.source
    failing2 = CBRClient(session=FakeSession([requests.ConnectionError("x")] * 3), sleep=lambda s: None)
    with pytest.raises(CBRError):
        get_rates(client=failing2, allow_fallback=False)
