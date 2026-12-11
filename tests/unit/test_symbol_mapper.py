import pytest

from algotrade.connectors.symbol_mapper import _normalise, discover, resolve


@pytest.mark.parametrize("raw,core", [
    ("XAUUSD", "XAUUSD"), ("XAUUSD.a", "XAUUSD"), ("XAUUSDm", "XAUUSD"), ("xauusd#", "XAUUSD"),
    ("EURUSD.pro", "EURUSD"), ("EURUSDc", "EURUSD"), ("NAS100cash", "NAS100"), ("#US100", "US100"), ("GOLD", "GOLD"),
])
def test_normalise(raw, core):
    assert _normalise(raw) == core


def test_discover_prefers_exact_alias():
    found = discover(["XAUUSD.a", "GOLD", "EURUSDm", "USTEC", "US30"])
    assert [m.broker_symbol for m in found["XAUUSD"]] == ["GOLD", "XAUUSD.a"]
    assert found["NAS100"][0].broker_symbol == "USTEC"
    assert found["EURUSD"][0].broker_symbol == "EURUSDm"


def test_missing_symbol_returns_none():
    assert resolve(["EURUSD", "GBPUSD"], "XAUUSD") is None


def test_override_wins():
    assert resolve(["XAUUSD", "XAUUSD.raw"], "XAUUSD", overrides={"XAUUSD": "XAUUSD.raw"}) == "XAUUSD.raw"


def test_does_not_confuse_similar_symbols():
    # XAGUSD (silver) and US30 must not map to gold / nasdaq
    found = discover(["XAGUSD", "US30", "US500"])
    assert found["XAUUSD"] == [] and found["NAS100"] == []
