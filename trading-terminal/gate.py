"""Risk gate: a candidate counts only if it passes every check. It never reads the test window.

    python gate.py --data data/ethusdt_5m_2d
"""
from __future__ import annotations

import argparse
from collections import Counter

# ---- thresholds: the only place they live. Do not loosen them to get more passes. ----
GATE = {
    "min_train_return_pct": 0.0,  # 1) train return must be > this
    "min_val_return_pct": 0.0,    # 1) validation return must be > this
    "max_gap_pp": 2.0,            # 2) |train - validation| return must be <= this
    "max_val_drawdown_pct": 1.5,  # 3) validation max drawdown must be <= this
    "min_val_trades": 2,          # 4) validation trade count must be >= this
}


def check(m: dict, g: dict = GATE) -> list[tuple[str, str]]:
    """Every failed check as (check, reason with the numbers behind it). Empty means PASS."""
    fails = []
    if m["train_ret"] <= g["min_train_return_pct"]:
        fails.append(("train_return", f"train return {m['train_ret']:+.2f}% <= {g['min_train_return_pct']:g}"))
    if m["val_ret"] <= g["min_val_return_pct"]:
        fails.append(("val_return", f"validation return {m['val_ret']:+.2f}% <= {g['min_val_return_pct']:g}"))
    gap = abs(m["train_ret"] - m["val_ret"])
    if gap > g["max_gap_pp"]:
        fails.append(("gap", f"train/validation gap {gap:.2f}pp > {g['max_gap_pp']:g}pp"))
    if m["val_dd"] > g["max_val_drawdown_pct"]:
        fails.append(("val_drawdown", f"validation drawdown {m['val_dd']:.2f}% > {g['max_val_drawdown_pct']:g}%"))
    if m["val_trades"] < g["min_val_trades"]:
        fails.append(("val_trades", f"validation trades {m['val_trades']} < {g['min_val_trades']}"))
    return fails


def distance(m: dict, g: dict = GATE) -> float:
    """How far a candidate is from passing (0 = passes). Only used to rank blocked ideas."""
    return (max(0.0, g["min_train_return_pct"] - m["train_ret"] + 0.01)
            + max(0.0, g["min_val_return_pct"] - m["val_ret"] + 0.01)
            + max(0.0, abs(m["train_ret"] - m["val_ret"]) - g["max_gap_pp"])
            + max(0.0, m["val_dd"] - g["max_val_drawdown_pct"])
            + 0.5 * max(0, g["min_val_trades"] - m["val_trades"]))


def apply(results: list[dict]) -> list[dict]:
    for r in results:
        r["fails"] = check(r)
        r["verdict"] = "BLOCK" if r["fails"] else "PASS"
        r["distance"] = distance(r)
    return results


def report(results: list[dict]) -> str:
    lines = []
    for r in results:
        if r["verdict"] == "PASS":
            lines.append(f"PASS  {r['name']}")
        else:
            lines.append(f"BLOCK {r['name']}: " + "; ".join(reason for _, reason in r["fails"]))
    passed = sum(r["verdict"] == "PASS" for r in results)
    top = Counter(c for r in results for c, _ in r["fails"]).most_common(1)
    lines.append(f"\ncandidates {len(results)} | passed {passed} | blocked {len(results) - passed}"
                 + (f" | top reason: {top[0][0]} ({top[0][1]})" if top else ""))
    return "\n".join(lines)


def main() -> None:
    import engine

    ap = argparse.ArgumentParser(description="Run every grid candidate through the risk gate.")
    ap.add_argument("--data", default="data/ethusdt_5m_2d")
    args = ap.parse_args()
    bars, n_train = engine.load_bars(args.data)
    results = apply([engine.evaluate(c, bars, n_train) for c in engine.grid()])
    print("gate: " + ", ".join(f"{k}={v}" for k, v in GATE.items()) + "\n")
    print(report(results))


if __name__ == "__main__":
    main()
