from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

SAMPLE_DIR = ROOT / "sample_data"

CBR_XML = """<?xml version="1.0" encoding="windows-1251"?>
<ValCurs Date="24.12.2026" name="Foreign Currency Market">
<Valute><CharCode>USD</CharCode><Nominal>1</Nominal><Name>Доллар США</Name><Value>80,0000</Value></Valute>
<Valute><CharCode>EUR</CharCode><Nominal>1</Nominal><Name>Евро</Name><Value>90,0000</Value></Valute>
<Valute><CharCode>CNY</CharCode><Nominal>10</Nominal><Name>Юаней</Name><Value>125,0000</Value></Valute>
<Valute><CharCode>JPY</CharCode><Nominal>100</Nominal><Name>Иен</Name><Value>52,0000</Value></Valute>
</ValCurs>
""".encode("cp1251")


@pytest.fixture
def rates_file(tmp_path: Path) -> Path:
    path = tmp_path / "cbr_rates.xml"
    path.write_bytes(CBR_XML)
    return path


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Тесты полностью офлайн: любой реальный HTTP-запрос считается ошибкой."""
    import requests

    def _blocked(*args, **kwargs):
        raise AssertionError("сетевой запрос в офлайн-тестах запрещён")

    monkeypatch.setattr(requests.Session, "request", _blocked)
