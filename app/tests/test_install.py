"""The installer (install.sh): lint when shellcheck is here, and a dry run that touches nothing."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "install.sh"


def run(*args):
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)


@pytest.mark.skipif(not shutil.which("shellcheck"), reason="shellcheck not installed")
def test_shellcheck():
    r = subprocess.run(["shellcheck", str(SCRIPT)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


def test_dry_run_https():
    r = run("--dry-run", "--yes", "--memory", str(ROOT / "examples" / "memory"), "--https", "cos.example.com")
    assert r.returncode == 0, r.stderr
    assert "Using this checkout" in r.stdout and "--profile https up -d --build" in r.stdout
    assert "Open:        https://cos.example.com" in r.stdout and not (ROOT / "app" / ".env").exists()


def test_bad_options():
    assert "pick one" in run("--https", "a", "--tunnel").stderr
    assert "unknown option" in run("--nope").stderr
    assert "--memory <folder> is needed" in run("--dry-run", "--yes").stderr
