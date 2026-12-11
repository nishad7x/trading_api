import pathlib

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_every_documented_strategy_is_classified():
    docs = {f"{p.parent.name}/{p.stem}" for p in (ROOT / "strategies").glob("*/*.md") if p.name != "README.md"}
    cls = yaml.safe_load((ROOT / "config/strategy_classification.yaml").read_text())
    assert docs == set(cls), docs ^ set(cls)
    valid = {"direct_xauusd", "direct_forex", "direct_nas100", "requires_adaptation", "not_applicable"}
    assert all(set(v["classes"]) <= valid and v["why"] for v in cls.values())


def test_generated_registry_in_sync():
    reg = yaml.safe_load((ROOT / "config/strategy_registry.yaml").read_text())["strategies"]
    assert len(reg) == 44
    assert all(r["entry_exit_rules"] and r["original_research"] for r in reg)
