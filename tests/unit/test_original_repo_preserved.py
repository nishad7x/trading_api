"""The original awesome-claude-trading scripts must keep working unchanged."""
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPTS = sorted((ROOT / "code" / "strategies").glob("*.py"))


def test_original_files_present():
    assert (ROOT / "code" / "qtlib.py").exists() and len(SCRIPTS) == 13


@pytest.mark.parametrize("script", SCRIPTS[:3], ids=lambda p: p.name)
def test_original_script_runs_offline(script):
    r = subprocess.run([sys.executable, str(script), "--synthetic"], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
