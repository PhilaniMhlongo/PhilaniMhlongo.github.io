"""Backtest engine and two long-only strategy families.

Timing: a signal uses bars up to the close of bar t and fills at the open of bar t+1.
Fees: FEE_BPS per side on every fill, including the forced exit at the end of the data.
Only train and validation are ever loaded here.

    python engine.py --data data/ethusdt_5m_2d
"""
from __future__ import annotations

import argparse
import itertools
from pathlib import Path

import numpy as np
import pandas as pd

from fetch_data import load_meta, load_window

FEE_BPS = 2.0

FAMILIES = {
    # Long after the fast EMA crosses above the slow EMA; exit when it crosses back below.
    "ema": {"grid": {"fast": [5, 9, 12], "slow": [21, 26, 50]},
            "space": {"fast": (3, 40, 1), "slow": (10, 120, 1)}},
    # Long when the close is `entry` standard deviations below its rolling mean; exit at the mean.
    "zscore": {"grid": {"window": [20, 50, 100], "entry": [1.5, 2.0, 2.5]},
               "space": {"window": (10, 120, 1), "entry": (1.0, 3.0, 0.1)}},
}


def is_valid(family: str, p: dict) -> bool:
    lo_hi = FAMILIES[family]["space"]
    in_space = all(lo_hi[k][0] <= p[k] <= lo_hi[k][1] for k in lo_hi) and set(p) == set(lo_hi)
    return in_space and (family != "ema" or p["fast"] < p["slow"])


def name(family: str, p: dict) -> str:
    return f"ema_{p['fast']}_{p['slow']}" if family == "ema" else f"zscore_{p['window']}_{p['entry']:.1f}"


def grid() -> list[dict]:
    out = []
    for fam, spec in FAMILIES.items():
        keys = list(spec["grid"])
        for combo in itertools.product(*(spec["grid"][k] for k in keys)):
            p = dict(zip(keys, combo))
            if is_valid(fam, p):
                out.append({"family": fam, "params": p})
    return out


def _latch(enter: np.ndarray, exit_: np.ndarray) -> np.ndarray:
    """1 from an enter event until the next exit event, else 0."""
    events = np.where(enter, 1.0, np.where(exit_, 0.0, np.nan))
    return pd.Series(events).ffill().fillna(0.0).to_numpy()


def signal(family: str, p: dict, close: np.ndarray) -> np.ndarray:
    """Target position decided at the close of each bar, from bars up to and including it."""
    c = pd.Series(np.asarray(close, dtype=float))
    if family == "ema":
        above = (c.ewm(span=p["fast"], adjust=False).mean() > c.ewm(span=p["slow"], adjust=False).mean()).to_numpy()
        before = np.r_[False, above[:-1]]
        warm = np.arange(len(c)) < p["slow"]  # the slow EMA hasn't seen enough bars yet
        return _latch(above & ~before & ~warm, ~above & before)
    if family == "zscore":
        mean, std = c.rolling(p["window"]).mean(), c.rolling(p["window"]).std()
        z = ((c - mean) / std).to_numpy()
        return _latch(z < -p["entry"], z >= 0)
    raise ValueError(f"unknown family {family}")


def backtest(opens: np.ndarray, sig: np.ndarray, fee_bps: float = FEE_BPS) -> tuple[np.ndarray, np.ndarray]:
    """Interval k runs from open[k] to open[k+1]; pos[k] = sig[k-1] (decided at close k-1, filled at open k).

    Returns (pos, net): the position held and the net return of each of the len(opens)-1 intervals.
    """
    opens = np.asarray(opens, dtype=float)
    pos = np.zeros(len(opens) - 1)
    pos[1:] = sig[: len(opens) - 2]
    fee = fee_bps / 1e4
    turnover = np.abs(np.diff(np.r_[0.0, pos]))  # fills at each open
    net = (1 + pos * (opens[1:] / opens[:-1] - 1)) * (1 - fee * turnover) - 1
    net[-1] = (1 + net[-1]) * (1 - fee * pos[-1]) - 1  # flat at the last open: nothing left unpriced
    return pos, net


def window_stats(pos: np.ndarray, net: np.ndarray, start: int, end: int) -> dict:
    """Stats over intervals [start, end). An interval belongs to the bar it starts on."""
    equity = np.r_[1.0, np.cumprod(1 + net[start:end])]
    drawdown = 1 - equity / np.maximum.accumulate(equity)
    before = pos[start - 1] if start > 0 else 0.0
    held = pos[start:end]
    return {"ret": float(equity[-1] - 1) * 100, "dd": float(drawdown.max()) * 100,
            "trades": int(np.sum(np.diff(np.r_[before, held]) > 0)), "exposure": float(held.mean()) * 100}


def load_bars(data_dir: str | Path) -> tuple[pd.DataFrame, int]:
    """Train and validation, concatenated so indicators warm up on history. Never the test window."""
    train, val = load_window(data_dir, "train"), load_window(data_dir, "val")
    return pd.DataFrame(train + val), len(train)


def evaluate(cand: dict, bars: pd.DataFrame, n_train: int, fee_bps: float = FEE_BPS) -> dict:
    fam, p = cand["family"], cand["params"]
    pos, net = backtest(bars["open"].to_numpy(), signal(fam, p, bars["close"].to_numpy()), fee_bps)
    tr, va = window_stats(pos, net, 0, n_train), window_stats(pos, net, n_train, len(net))
    return {"name": name(fam, p), "family": fam, "params": p,
            "train_ret": tr["ret"], "val_ret": va["ret"], "train_dd": tr["dd"], "val_dd": va["dd"],
            "train_trades": tr["trades"], "val_trades": va["trades"], "val_exposure": va["exposure"]}


def buy_and_hold(bars: pd.DataFrame, n_train: int) -> dict:
    o = bars["open"].to_numpy()
    rt = (1 - FEE_BPS / 1e4) ** 2  # one entry fee and one exit fee
    return {"train_ret": (o[n_train] / o[0] * rt - 1) * 100, "val_ret": (o[-1] / o[n_train] * rt - 1) * 100}


def table(rows: list[dict]) -> str:
    head = f"{'candidate':<16}{'train':>9}{'val':>9}{'val_dd':>8}{'trades':>8}"
    lines = [head] + [f"{r['name']:<16}{r['train_ret']:>+8.2f}%{r['val_ret']:>+8.2f}%{r['val_dd']:>7.2f}%{r['val_trades']:>8}"
                      for r in rows]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="Backtest the parameter grid on train and validation.")
    ap.add_argument("--data", default="data/ethusdt_5m_2d")
    args = ap.parse_args()
    bars, n_train = load_bars(args.data)
    meta = load_meta(args.data)
    cands = grid()
    for fam, spec in FAMILIES.items():
        sizes = " x ".join(f"{k} {v}" for k, v in spec["grid"].items())
        print(f"grid {fam:<7} {sizes} = {sum(c['family'] == fam for c in cands)} candidates")
    print(f"total {len(cands)} candidates | {meta['symbol']} {meta['interval']} | train {n_train} bars, "
          f"validation {len(bars) - n_train} bars | fees {FEE_BPS} bps/side, fills at next open\n")
    print(table([evaluate(c, bars, n_train) for c in cands]))
    bh = buy_and_hold(bars, n_train)
    print(f"\nbuy & hold (with fees): train {bh['train_ret']:+.2f}%  validation {bh['val_ret']:+.2f}%")


if __name__ == "__main__":
    main()
