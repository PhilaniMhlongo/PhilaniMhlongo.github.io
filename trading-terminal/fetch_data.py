"""Real OHLCV bars from Binance's public data archive, split 60/20/20 by time.

The guide uses Kraken's public API. Kraken was blocked in the build sandbox and returns at
most 720 bars per call, so this reads Binance's daily kline archive instead: real exchange
bars, no API key, months of history, every file checked against its published sha256.

    python fetch_data.py --symbol ETHUSDT --interval 5m --days 2
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import urllib.error
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ARCHIVE = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data/spot/daily/klines"
STEP = {"1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "2h": 7200, "4h": 14400}
SPLIT = (0.6, 0.2)  # train, validation; the rest is the locked test window
FILES = {"train": "train.json", "val": "val.json", "test": "test.locked.json"}


def iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _get(url: str) -> bytes | None:
    try:
        with urllib.request.urlopen(url, timeout=60) as resp:
            return resp.read()
    except urllib.error.HTTPError as err:
        if err.code in (403, 404):  # file not published (yet)
            return None
        raise


def fetch_day(symbol: str, interval: str, day: date) -> list[dict] | None:
    url = f"{ARCHIVE}/{symbol}/{interval}/{symbol}-{interval}-{day.isoformat()}.zip"
    blob = _get(url)
    if blob is None:
        return None
    checksum = _get(url + ".CHECKSUM")
    if checksum is None or hashlib.sha256(blob).hexdigest() != checksum.split()[0].decode():
        raise ValueError(f"sha256 check failed for {url}")
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        text = zf.read(zf.namelist()[0]).decode()
    bars = []
    for row in csv.reader(io.StringIO(text)):
        if not row or not row[0].isdigit():  # some archive files start with a header row
            continue
        ts = int(row[0])
        ts = ts // 1_000_000 if ts > 10**14 else ts // 1000  # spot files from 2025 on use microseconds
        o, h, l, c, v = (float(x) for x in row[1:6])
        bars.append({"timestamp": ts, "open": o, "high": h, "low": l, "close": c, "volume": v})
    return bars


def fetch(symbol: str, interval: str, days: int, end: date | None) -> tuple[list[dict], list[str]]:
    """The last `days` complete UTC days ending at `end` (default: newest published day)."""
    day = end or datetime.now(timezone.utc).date() - timedelta(days=1)
    chunks, used, skipped = [], [], 0
    while len(chunks) < days:
        bars = fetch_day(symbol, interval, day)
        if bars is None:
            if not chunks and end is None and skipped < 3:  # newest file may not be out yet
                skipped += 1
                day -= timedelta(days=1)
                continue
            raise SystemExit(f"archive has no {symbol} {interval} file for {day}")
        chunks.append(bars)
        used.append(day.isoformat())
        day -= timedelta(days=1)
    return [b for chunk in reversed(chunks) for b in chunk], sorted(used)


def clean(bars: list[dict], step: int) -> tuple[list[dict], int, list[dict]]:
    bars = sorted(bars, key=lambda b: b["timestamp"])
    out, seen = [], set()
    for b in bars:
        if b["timestamp"] not in seen:
            seen.add(b["timestamp"])
            out.append(b)
    bad = [b for b in out if not (b["low"] <= min(b["open"], b["close"]) <= max(b["open"], b["close"]) <= b["high"] and b["low"] > 0)]
    if bad:
        raise ValueError(f"{len(bad)} bars fail OHLC sanity, first at {iso(bad[0]['timestamp'])}")
    gaps = [
        {"after": iso(a["timestamp"]), "before": iso(b["timestamp"]), "missing_bars": (b["timestamp"] - a["timestamp"]) // step - 1}
        for a, b in zip(out, out[1:])
        if b["timestamp"] - a["timestamp"] > step
    ]
    return out, len(bars) - len(out), gaps


def load_window(data_dir: str | Path, name: str) -> list[dict]:
    """The only sanctioned way to read bars. The test window stays locked unless UNLOCK_TEST=1."""
    if name == "test" and os.environ.get("UNLOCK_TEST") != "1":
        raise PermissionError("test window is locked: set UNLOCK_TEST=1 only after the user says 'unlock test'")
    return json.loads((Path(data_dir) / "bars" / FILES[name]).read_text())


def load_meta(data_dir: str | Path) -> dict:
    return json.loads((Path(data_dir) / "meta.json").read_text())


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--symbol", default="ETHUSDT")
    ap.add_argument("--interval", default="5m", choices=sorted(STEP))
    ap.add_argument("--days", type=int, default=2)
    ap.add_argument("--end", type=date.fromisoformat, help="last UTC day to include (default: newest published)")
    ap.add_argument("--out", help="output folder (default: data/<symbol>_<interval>_<days>d)")
    args = ap.parse_args()

    step = STEP[args.interval]
    raw, days_used = fetch(args.symbol, args.interval, args.days, args.end)
    bars, dupes, gaps = clean(raw, step)

    n = len(bars)
    a, b = int(n * SPLIT[0]), int(n * (SPLIT[0] + SPLIT[1]))
    windows = {"train": bars[:a], "val": bars[a:b], "test": bars[b:]}

    out = Path(args.out or f"data/{args.symbol.lower()}_{args.interval}_{args.days}d")
    (out / "bars").mkdir(parents=True, exist_ok=True)
    for name, rows in windows.items():
        (out / "bars" / FILES[name]).write_text(json.dumps(rows, separators=(",", ":")))
    meta = {
        "source": "Binance public data archive (spot daily klines)",
        "symbol": args.symbol,
        "interval": args.interval,
        "step_seconds": step,
        "days": days_used,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "bars": n,
        "duplicates_dropped": dupes,
        "gaps": gaps,
        "first": iso(bars[0]["timestamp"]),
        "last": iso(bars[-1]["timestamp"]),
        "windows": {
            k: {"bars": len(v), "first": iso(v[0]["timestamp"]), "last": iso(v[-1]["timestamp"]),
                "first_ts": v[0]["timestamp"], "last_ts": v[-1]["timestamp"], "locked": k == "test"}
            for k, v in windows.items()
        },
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2))

    print(f"source   {meta['source']}: {args.symbol} {args.interval}, days {', '.join(days_used)}")
    print(f"range    {meta['first']} -> {meta['last']}")
    print(f"bars     {n} (duplicates dropped: {dupes})")
    print(f"gaps     {len(gaps)}" + "".join(f"\n         {g['after']} -> {g['before']}: {g['missing_bars']} missing" for g in gaps))
    for k, w in meta["windows"].items():
        lock = "  LOCKED" if w["locked"] else ""
        print(f"{k:<8} {w['bars']:>6} bars  {w['first']} -> {w['last']}{lock}")
    print(f"saved    {out}/")


if __name__ == "__main__":
    main()
