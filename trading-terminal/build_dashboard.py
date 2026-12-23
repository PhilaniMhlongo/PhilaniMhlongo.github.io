"""Write dashboard.html: one self-contained page with the data inlined. No server, no CDN.

It reads what the pipeline wrote (meta, rounds, lessons, paper, kill switch) plus the train and
validation bars for the chart. It never reads the test window: that region is drawn as locked.

    python build_dashboard.py --data data/ethusdt_5m_2d data/ethusdt_5m_30d
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import killswitch
import memory
from fetch_data import load_meta, load_window

MAX_CANDLES = 480
BUCKETS = (1, 2, 3, 6, 12, 24, 48, 96)  # bars per candle
TEMPLATE = Path(__file__).with_name("dashboard_template.html")


def candles(rows: list[dict], bucket: int) -> list[list[float]]:
    out = []
    for i in range(0, len(rows), bucket):
        c = rows[i:i + bucket]
        out.append([c[0]["timestamp"], c[0]["open"], max(b["high"] for b in c), min(b["low"] for b in c), c[-1]["close"]])
    return out


def read_json(path: Path):
    return json.loads(path.read_text()) if path.exists() else None


def dataset(d: str) -> dict:
    meta = load_meta(d)
    train, val = load_window(d, "train"), load_window(d, "val")
    bucket = next((b for b in BUCKETS if (len(train) + len(val)) / b <= MAX_CANDLES), BUCKETS[-1])
    lessons = memory.load(d)
    return {"id": Path(d).name, "meta": meta, "bucket": bucket,
            "train": candles(train, bucket), "val": candles(val, bucket),
            "rounds": read_json(Path(d, "rounds.json")), "paper": read_json(Path(d, "paper.json")),
            "lessons": lessons[-40:], "lessons_total": len(lessons)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", nargs="+", default=["data/ethusdt_5m_2d"])
    ap.add_argument("--out", default="dashboard.html")
    args = ap.parse_args()
    payload = {"generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
               "killswitch": killswitch.status(), "datasets": [dataset(d) for d in args.data]}
    data = json.dumps(payload, separators=(",", ":"), default=float).replace("</", "<\\/")
    html = TEMPLATE.read_text().replace("/*__DATA__*/null", data)
    Path(args.out).write_text(html)
    print(f"wrote {args.out} ({len(html) / 1024:.0f} KB) for {', '.join(args.data)}")


if __name__ == "__main__":
    main()
