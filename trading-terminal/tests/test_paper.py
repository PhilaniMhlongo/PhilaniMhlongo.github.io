import ast
from pathlib import Path

import pytest

import killswitch
import paper

ROOT = Path(__file__).resolve().parents[1]
FEE = paper.FEE_BPS / 1e4


def bar(ts, o, h, l, c):
    return {"timestamp": ts, "open": o, "high": h, "low": l, "close": c, "volume": 1.0}


def flat(n, px=100.0, start=0):
    return [bar(start + i * 300, px, px + 0.1, px - 0.1, px) for i in range(n)]


def never():
    return False


def test_strategy_code_cannot_import_the_kill_switch_or_paper_book():
    for f in ["engine.py", "gate.py", "memory.py", "run_loop.py", "optimize.py"]:
        tree = ast.parse((ROOT / f).read_text())
        names = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        names |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        assert not names & {"killswitch", "paper"}, f


def test_round_trip_pays_fees_on_both_fills():
    bars = flat(6)
    out = paper.simulate(bars, [1, 1, 0, 0, 0, 0], kill=never)
    assert len(out["trades"]) == 1 and out["trades"][0]["reason"] == "signal exit"
    assert out["return_pct"] == pytest.approx(((1 - FEE) ** 2 - 1) * 100)


def test_limit_entry_does_not_chase_a_runaway_price():
    bars = [bar(0, 100, 100, 100, 100), bar(300, 101, 102, 100.5, 101.5), bar(600, 101.5, 102, 101, 101.5)]
    out = paper.simulate(bars, [1, 0, 0], kill=never)  # limit at 100, next bar never trades that low
    assert out["trades"] == []


def test_stop_caps_the_loss_and_gaps_fill_at_the_open():
    bars = flat(3) + [bar(900, 100, 100, 99.5, 99.6), bar(1200, 97, 97, 96, 96)]
    out = paper.simulate(bars, [1, 1, 1, 1, 1], kill=never)
    t = out["trades"][0]
    assert t["reason"] == "stop" and t["exit_px"] == 97  # stop at 99 was gapped through: filled at the open


def test_kill_switch_flattens_and_blocks_orders(tmp_path):
    state = tmp_path / "ks.json"
    bars = flat(8)
    calls = {"n": 0}

    def kill():
        calls["n"] += 1
        return calls["n"] >= 3  # engages on the third bar

    out = paper.simulate(bars, [1] * 8, kill=kill)
    assert [t["reason"] for t in out["trades"]] == ["kill switch"]
    assert out["events"][0]["event"] == "kill switch engaged"
    killswitch.engage("test", state)
    assert killswitch.engaged(state)
    killswitch.release(state)
    assert not killswitch.engaged(state)
    state.write_text("{not json")
    assert killswitch.engaged(state)  # unreadable state fails closed


def test_daily_loss_cap_halts_entries_until_the_next_utc_day():
    day = 86400
    crash = [bar(0, 100, 100, 100, 100), bar(300, 100, 100, 99.2, 99.2), bar(600, 99.2, 99.2, 99.1, 99.1)]
    later = flat(4, 99.1, start=900)
    next_day = flat(3, 99.1, start=day)
    bars = crash + later + next_day
    cfg = paper.PaperConfig(stop_pct=5.0, daily_loss_cap_pct=0.5)
    out = paper.simulate(bars, [1] * len(bars), cfg, kill=never)
    assert any("daily loss cap" in e["event"] for e in out["events"])
    reasons = [t["reason"] for t in out["trades"]]
    assert reasons[0] == "daily loss cap"
    assert all(paper._day(t["entry_ts"]) == paper._day(day) for t in out["trades"][1:])  # re-entry only next day
