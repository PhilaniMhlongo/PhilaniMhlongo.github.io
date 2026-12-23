import json
from pathlib import Path

import pytest

import fetch_data

ROOT = Path(__file__).resolve().parents[1]


def test_test_window_needs_explicit_unlock(tmp_path, monkeypatch):
    (tmp_path / "bars").mkdir()
    (tmp_path / "bars" / "test.locked.json").write_text(json.dumps([{"timestamp": 1}]))
    monkeypatch.delenv("UNLOCK_TEST", raising=False)
    with pytest.raises(PermissionError):
        fetch_data.load_window(tmp_path, "test")
    monkeypatch.setenv("UNLOCK_TEST", "1")
    assert fetch_data.load_window(tmp_path, "test") == [{"timestamp": 1}]


def test_nothing_but_the_loader_names_the_test_file():
    offenders = [
        str(p.relative_to(ROOT)) for p in ROOT.rglob("*")
        if p.suffix in {".py", ".html", ".js"} and "repos" not in p.parts and p.name not in {"fetch_data.py", "test_lock.py"}
        and "test.locked" in p.read_text(errors="ignore")
    ]
    assert offenders == []


def test_engine_loads_only_train_and_validation(monkeypatch):
    seen = []
    monkeypatch.setattr("engine.load_window", lambda d, name: seen.append(name) or [
        {"timestamp": i, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 0.0} for i in range(5)])
    import engine
    engine.load_bars("anything")
    assert seen == ["train", "val"]
