"""Lessons from blocked candidates: one JSON line each, read before every round.

The guide uses mem0 here. These lessons are structured records that need exact lookups
("was this exact parameter set already blocked, and why?"), so a JSONL file does the job
with no embedding model, no API key, and nothing merged or rewritten behind your back.

    python memory.py --data data/ethusdt_5m_2d
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path


def path(data_dir: str | Path) -> Path:
    return Path(data_dir) / "lessons.jsonl"


def key(family: str, params: dict) -> str:
    return json.dumps([family, params], sort_keys=True)


def save(data_dir: str | Path, round_no: int, results: list[dict]) -> int:
    """Append one lesson per blocked candidate: what failed and the numbers behind it."""
    blocked = [r for r in results if r["verdict"] == "BLOCK"]
    with path(data_dir).open("a") as f:
        for r in blocked:
            f.write(json.dumps({
                "round": round_no, "candidate": r["name"], "family": r["family"], "params": r["params"],
                "failed": [c for c, _ in r["fails"]], "reason": "; ".join(msg for _, msg in r["fails"]),
                "train_ret": round(r["train_ret"], 3), "val_ret": round(r["val_ret"], 3),
                "val_dd": round(r["val_dd"], 3), "val_trades": r["val_trades"],
            }) + "\n")
    return len(blocked)


def load(data_dir: str | Path) -> list[dict]:
    p = path(data_dir)
    return [json.loads(line) for line in p.read_text().splitlines() if line.strip()] if p.exists() else []


def blocked_keys(lessons: list[dict]) -> set[str]:
    return {key(l["family"], l["params"]) for l in lessons}


def render(lessons: list[dict], limit: int | None = None) -> str:
    rows = lessons[-limit:] if limit else lessons
    return "\n".join(
        f"r{l['round']} {l['candidate']:<15} {l['reason']} "
        f"(train {l['train_ret']:+.2f}%, val {l['val_ret']:+.2f}%, dd {l['val_dd']:.2f}%, {l['val_trades']} trades)"
        for l in rows)


def summary(lessons: list[dict]) -> str:
    if not lessons:
        return "memory: empty"
    checks = Counter(c for l in lessons for c in l["failed"])
    fams = Counter(l["family"] for l in lessons)
    return (f"memory: {len(lessons)} lessons | by family " + ", ".join(f"{k} {v}" for k, v in fams.items())
            + " | failed checks " + ", ".join(f"{k} {v}" for k, v in checks.most_common()))


def main() -> None:
    ap = argparse.ArgumentParser(description="Print the lessons stored for a dataset.")
    ap.add_argument("--data", default="data/ethusdt_5m_2d")
    args = ap.parse_args()
    lessons = load(args.data)
    print(summary(lessons))
    if lessons:
        print(render(lessons))


if __name__ == "__main__":
    main()
