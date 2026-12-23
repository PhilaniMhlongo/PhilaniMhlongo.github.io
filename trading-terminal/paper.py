"""Paper execution only: no exchange keys, no broker, nothing is ever sent anywhere. Fills are
simulated on bars. It runs only strategies that PASSED the gate, and only on bars newer than
every dataset, so it never touches train, validation or a locked test window.

Order rules
- Entries and planned exits are limit orders at the last close, good for one bar.
- Every position gets a protective stop order (a gap through it fills at the open).
- A daily loss cap flattens the book and halts new entries for the rest of the UTC day.
- The kill switch is checked before every bar's orders; engaged, it flattens and blocks orders.

    python paper.py --data data/ethusdt_5m_30d
"""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import killswitch
from engine import FEE_BPS, signal


@dataclass
class PaperConfig:
    stop_pct: float = 1.0            # protective stop, % below the entry price
    daily_loss_cap_pct: float = 1.0  # halt for the UTC day after losing this much from the day's start
    fee_bps: float = FEE_BPS
    capital: float = 10_000.0


def _day(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def simulate(bars: list[dict], sig, cfg: PaperConfig = PaperConfig(), kill=killswitch.engaged) -> dict:
    """Replay bars through a one-position paper book. sig[k] is decided at the close of bar k."""
    fee = cfg.fee_bps / 1e4
    cash, qty, stop, entry = cfg.capital, 0.0, 0.0, None
    day, day_start, halted, flatten_next = None, cfg.capital, False, False
    trades, events, equity = [], [], [cfg.capital]

    def close_position(px: float, ts: int, reason: str) -> None:
        nonlocal cash, qty
        cash = qty * px * (1 - fee)
        trades.append({**entry, "exit_ts": ts, "exit_px": px, "reason": reason,
                       "pnl_pct": (cash / entry["cash_in"] - 1) * 100})
        qty = 0.0

    for k in range(1, len(bars)):
        b, prev = bars[k], bars[k - 1]
        if _day(b["timestamp"]) != day:
            day, halted = _day(b["timestamp"]), False
            day_start = cash + qty * prev["close"]
        if kill():  # checked before any order this bar
            if qty:
                close_position(b["open"], b["timestamp"], "kill switch")
            if not events or events[-1]["event"] != "kill switch engaged":
                events.append({"ts": b["timestamp"], "event": "kill switch engaged"})
            equity.append(cash)
            continue
        if flatten_next and qty:
            close_position(b["open"], b["timestamp"], "daily loss cap")
        flatten_next = False
        if qty and b["low"] <= stop:  # protective stop first: the conservative intrabar order
            close_position(min(b["open"], stop), b["timestamp"], "stop")
        limit = prev["close"]
        if not qty and sig[k - 1] == 1 and not halted and b["low"] <= limit:
            px = min(b["open"], limit)
            entry = {"entry_ts": b["timestamp"], "entry_px": px, "cash_in": cash}
            qty, cash, stop = cash * (1 - fee) / px, 0.0, px * (1 - cfg.stop_pct / 100)
            if b["low"] <= stop:  # entered and stopped in the same bar
                close_position(stop, b["timestamp"], "stop")
        elif qty and sig[k - 1] == 0 and b["high"] >= limit:
            close_position(max(b["open"], limit), b["timestamp"], "signal exit")
        eq = cash + qty * b["close"]
        if not halted and eq <= day_start * (1 - cfg.daily_loss_cap_pct / 100):
            halted, flatten_next = True, True
            events.append({"ts": b["timestamp"], "event": f"daily loss cap hit ({(eq / day_start - 1) * 100:.2f}%)"})
        equity.append(eq)

    if qty:
        close_position(bars[-1]["close"], bars[-1]["timestamp"], "end of data")
        equity[-1] = cash
    peak, dd = equity[0], 0.0
    for e in equity:
        peak = max(peak, e)
        dd = max(dd, 1 - e / peak)
    return {"trades": trades, "events": events, "final_equity": equity[-1],
            "return_pct": (equity[-1] / cfg.capital - 1) * 100, "max_dd_pct": dd * 100}


def forward_bars(meta: dict) -> list[dict]:
    """Bars published after the newest dataset's last bar."""
    from fetch_data import fetch_day

    newest = max(json.loads(p.read_text())["windows"]["test"]["last_ts"] for p in Path("data").glob("*/meta.json"))
    first = datetime.fromtimestamp(newest, timezone.utc).date() + timedelta(days=1)
    bars, day = [], first
    while day < datetime.now(timezone.utc).date():
        got = fetch_day(meta["symbol"], meta["interval"], day)
        if got is None:
            break
        bars += got
        day += timedelta(days=1)
    return bars


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", default="data/ethusdt_5m_30d")
    args = ap.parse_args()
    meta = json.loads(Path(args.data, "meta.json").read_text())
    rounds = json.loads(Path(args.data, "rounds.json").read_text())
    passed = [r for h in rounds["rounds"] for r in h["results"] if r["verdict"] == "PASS"]
    out = {"mode": "PAPER TRADING ONLY", "config": asdict(PaperConfig()), "killswitch": killswitch.status(),
           "strategies": [r["name"] for r in passed], "runs": []}
    print(f"PAPER TRADING ONLY | kill switch: {'ENGAGED' if out['killswitch']['engaged'] else 'off'}")
    if not passed:
        out.update(status="idle", reason="no strategy passed the gate, so nothing trades")
    else:
        bars = forward_bars(meta)
        if not bars:
            out.update(status="idle", reason="no bars published after the newest dataset yet")
        else:
            out["status"], out["forward"] = "ran", {"bars": len(bars), "first_ts": bars[0]["timestamp"], "last_ts": bars[-1]["timestamp"]}
            for r in passed:
                sig = signal(r["family"], r["params"], [b["close"] for b in bars])
                out["runs"].append({"strategy": r["name"], **simulate(bars, sig)})
    print(out.get("reason") or "\n".join(f"{x['strategy']}: {x['return_pct']:+.2f}% over {len(x['trades'])} trades" for x in out["runs"]))
    Path(args.data, "paper.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
