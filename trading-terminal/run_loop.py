"""Prompt 8: run N rounds end to end, then measure the ceiling of the whole search space.

Each round: read memory -> propose -> backtest (train + validation, 2 bps fees) -> gate ->
save every BLOCK to memory -> (with --proposer dspy) optimize the proposal prompt.
The test window is never loaded and the gate is never loosened between rounds.

    python run_loop.py --data data/ethusdt_5m_2d --fresh
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from statistics import median

import numpy as np

import engine
import gate
import memory


def sample(rng: np.random.Generator, family: str) -> dict:
    space = engine.FAMILIES[family]["space"]
    while True:
        p = {k: int(rng.integers(lo, hi + 1)) if isinstance(step, int)
             else round(lo + step * int(rng.integers(0, round((hi - lo) / step) + 1)), 1)
             for k, (lo, hi, step) in space.items()}
        if engine.is_valid(family, p):
            return p


def mutate(rng: np.random.Generator, family: str, p: dict) -> dict:
    q = {}
    for k, (lo, hi, step) in engine.FAMILIES[family]["space"].items():
        if isinstance(step, int):
            span = max(1, (hi - lo) // 10)
            q[k] = int(np.clip(p[k] + rng.integers(-span, span + 1), lo, hi))
        else:
            q[k] = round(float(np.clip(p[k] + step * rng.integers(-3, 4), lo, hi)), 1)
    return q


def propose_search(lessons: list[dict], tested: set[str], n: int, rng: np.random.Generator) -> list[dict]:
    """Memory-guided search, no model calls. Half the slots mutate the five blocked ideas that came
    closest to passing (gate.distance on their stored numbers); the rest explore at random.
    Never proposes a parameter set that memory or an earlier round already tested."""
    parents = sorted(lessons, key=gate.distance)[:5]
    out, seen = [], set(tested)
    for _ in range(20_000):
        if len(out) == n:
            break
        if parents and len(out) < n // 2:
            par = parents[len(out) % len(parents)]
            fam, p = par["family"], mutate(rng, par["family"], par["params"])
        else:
            fam = str(rng.choice(list(engine.FAMILIES)))
            p = sample(rng, fam)
        k = memory.key(fam, p)
        if engine.is_valid(fam, p) and k not in seen:
            seen.add(k)
            out.append({"family": fam, "params": p})
    return out


def dense_space() -> list[dict]:
    """Every parameter set on a fine grid over both families' full ranges."""
    out = [{"family": "ema", "params": {"fast": f, "slow": s}}
           for s in range(10, 121, 2) for f in range(3, 41) if f < s]
    out += [{"family": "zscore", "params": {"window": w, "entry": round(e / 10, 1)}}
            for w in range(10, 121, 2) for e in range(10, 31)]
    return out


def ceiling(bars, n_train: int) -> dict:
    results = gate.apply([engine.evaluate(c, bars, n_train) for c in dense_space()])
    passed = sorted((r for r in results if r["verdict"] == "PASS"), key=lambda r: -r["val_ret"])
    closest = sorted(results, key=gate.distance)[:5]
    return {"searched": len(results), "passed": len(passed),
            "fail_counts": dict(Counter(c for r in results for c, _ in r["fails"]).most_common()),
            "passers": passed[:10], "closest": closest}


def null_ceiling(bars, n_train: int, seeds: int) -> dict:
    """The same full search on random walks with the real data's bar count and volatility.
    Shows how many gate passes pure noise produces, i.e. what luck looks like here."""
    close = bars["close"].to_numpy()
    vol = float(np.std(np.diff(np.log(close))))
    counts = []
    for s in range(seeds):
        rng = np.random.default_rng(1000 + s)
        walk = close[0] * np.exp(np.cumsum(rng.normal(0, vol, len(close))))
        fake = bars.assign(close=walk, open=np.r_[close[0], walk[:-1]])
        counts.append(ceiling(fake, n_train)["passed"])
    return {"seeds": seeds, "per_bar_vol": vol, "passes": counts, "mean": float(np.mean(counts))}


def run(data_dir: str, rounds: int, per_round: int, proposer: str, seed: int, fresh: bool, null_seeds: int = 10,
        yes: bool = False) -> dict:
    if proposer == "dspy":  # paid model calls: print the budget for every round and wait for --yes
        import optimize
        b = optimize.budget()
        planned, cap = rounds * (b["planned_calls"] + 1), rounds * (b["hard_cap"] + 1)
        print(f"--proposer dspy: {rounds} rounds x (1 proposal call + 1 prompt optimization) = "
              f"{planned} model calls planned, hard cap {cap}")
        for m in dict.fromkeys([optimize.MODEL, "claude-opus-5-6", "claude-fable-5-2"]):
            print(f"  rough cost on {m}: ${optimize.estimate(planned, m):.2f} planned, ${optimize.estimate(cap, m):.2f} at the cap")
        if not yes:
            print("dry run: nothing sent. Re-run with --yes to spend it.")
            return {}
    if fresh and memory.path(data_dir).exists():
        memory.path(data_dir).unlink()
    bars, n_train = engine.load_bars(data_dir)
    rng = np.random.default_rng(seed)
    history: list[dict] = []

    for r in range(1, rounds + 1):
        lessons = memory.load(data_dir)
        print(f"\n=== round {r} ===\n1. read memory -> {memory.summary(lessons)}")
        if lessons:
            print("   closest blocked ideas so far:\n   " + memory.render(sorted(lessons, key=gate.distance)[:3]).replace("\n", "\n   "))
        tested = memory.blocked_keys(lessons) | {memory.key(x["family"], x["params"]) for h in history for x in h["results"]}

        if not lessons and not history:
            source, cands = "grid", engine.grid()
        elif proposer == "dspy":
            import optimize  # paid model calls: only reached with --proposer dspy
            source, cands = "dspy", [c for c in optimize.propose(lessons, per_round) if memory.key(c["family"], c["params"]) not in tested]
        else:
            source, cands = "search", propose_search(lessons, tested, per_round, rng)
        print(f"2. propose ({source}) -> {len(cands)} candidates: " + ", ".join(engine.name(c["family"], c["params"]) for c in cands))

        results = gate.apply([engine.evaluate(c, bars, n_train) for c in cands])
        print(f"3. backtest train + validation, {engine.FEE_BPS:g} bps/side\n4. gate")
        print("   " + gate.report(results).replace("\n", "\n   "))
        print(f"5. memory <- {memory.save(data_dir, r, results)} lessons")
        if proposer == "dspy":
            import optimize
            print("6. optimize proposal prompt (dspy):")
            optimize.optimize(data_dir, yes=True)
        else:
            print("6. optimize: skipped (search proposer makes no model calls; use --proposer dspy)")

        passed = sum(x["verdict"] == "PASS" for x in results)
        top = Counter(c for x in results for c, _ in x["fails"]).most_common(1)
        dist = median(gate.distance(x) for x in results) if results else float("nan")
        history.append({"round": r, "proposer": source, "results": results, "passed": passed,
                        "blocked": len(results) - passed, "top_reason": top[0][0] if top else None,
                        "median_distance": dist})
        print(f"ROUND {r}: candidates {len(results)} | passed {passed} | blocked {len(results) - passed}"
              f" | top reason {top[0][0] if top else '-'} | median distance to passing {dist:.2f}")

    print("\n=== rounds side by side ===")
    print(f"{'round':<7}{'proposer':<10}{'cands':>6}{'passed':>8}{'blocked':>9}  {'top reason':<14}{'median dist':>12}  best validation")
    for h in history:
        best = max(h["results"], key=lambda x: x["val_ret"], default=None)
        print(f"{h['round']:<7}{h['proposer']:<10}{len(h['results']):>6}{h['passed']:>8}{h['blocked']:>9}  "
              f"{h['top_reason'] or '-':<14}{h['median_distance']:>12.2f}  "
              + (f"{best['val_ret']:+.2f}% {best['name']}" if best else "-"))
    first = {memory.key(x["family"], x["params"]) for x in history[0]["results"]}
    for h in history[1:]:
        keys = {memory.key(x["family"], x["params"]) for x in h["results"]}
        fams = Counter(x["family"] for x in h["results"])
        print(f"round {h['round']} vs round 1: {len(keys & first)} repeated parameter sets, "
              f"{len(keys - first)} new | families " + ", ".join(f"{k} {v}" for k, v in fams.items()))

    print("\n=== search-space ceiling (every parameter set on a fine grid) ===")
    ceil = ceiling(bars, n_train)
    print(f"{ceil['passed']} of {ceil['searched']} parameter sets pass the gate | failed checks: "
          + ", ".join(f"{k} {v}" for k, v in ceil["fail_counts"].items()))
    if ceil["passed"]:
        print(f"found by testing {ceil['searched']} sets against one validation window: expect some to pass by luck.")
        print(engine.table(ceil["passers"]))
    else:
        print("no proposer, LLM or not, can score above 0 on this data with these families. closest:")
        print(engine.table(ceil["closest"]))
    if null_seeds:
        ceil["null"] = null_ceiling(bars, n_train, null_seeds)
        n = ceil["null"]
        print(f"same search on {n['seeds']} random walks with this volatility: passes per walk {n['passes']} "
              f"(mean {n['mean']:.1f}) vs {ceil['passed']} on the real data")

    out = {"dataset": str(data_dir), "gate": gate.GATE, "fee_bps": engine.FEE_BPS, "proposer": proposer,
           "buy_and_hold": engine.buy_and_hold(bars, n_train), "rounds": history, "ceiling": ceil}
    Path(data_dir, "rounds.json").write_text(json.dumps(out, indent=1, default=float))
    print(f"\nsaved {data_dir}/rounds.json and {memory.path(data_dir)}")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", default="data/ethusdt_5m_2d")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--per-round", type=int, default=18)
    ap.add_argument("--proposer", choices=["search", "dspy"], default="search")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--fresh", action="store_true", help="clear this dataset's memory first")
    ap.add_argument("--null-seeds", type=int, default=10, help="random walks for the luck baseline (0 = skip)")
    ap.add_argument("--yes", action="store_true", help="with --proposer dspy: actually call the model and spend money")
    args = ap.parse_args()
    run(args.data, args.rounds, args.per_round, args.proposer, args.seed, args.fresh, args.null_seeds, yes=args.yes)


if __name__ == "__main__":
    main()
