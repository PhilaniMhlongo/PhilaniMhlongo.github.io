# Paper trading terminal (ETHUSDT, 5-minute bars)

A research loop built from the "self-improving trading terminal" guide: real bars, a fee-aware backtest, a strict risk gate, a memory of blocked ideas, an optional dspy prompt optimizer, and a static dashboard.

**Paper trading only.** There are no exchange keys and no broker calls, and nothing here places a real order. Rules: [CLAUDE.md](CLAUDE.md). Design notes: [PLAN.md](PLAN.md).

Open `dashboard.html` in a browser. It is one self-contained file (no server, no CDN).

## Run

```bash
pip install -r requirements.txt
python fetch_data.py --days 2                     # real bars, 60/20/20 split by time, test window locked
python engine.py --data data/ethusdt_5m_2d        # 18-candidate grid, 2 bps per side, fills at the next open
python gate.py --data data/ethusdt_5m_2d          # PASS or BLOCK, with every failed check and its numbers
python run_loop.py --data data/ethusdt_5m_2d      # 3 rounds: read memory, propose, backtest, gate, remember
python paper.py --data data/ethusdt_5m_2d         # paper execution, idle unless a strategy passed
python build_dashboard.py --data data/ethusdt_5m_2d data/ethusdt_5m_30d
python -m pytest -q
```

The longer run: `python fetch_data.py --days 30 --end 2026-12-20`. It ends on Dec 20 so its test window doesn't overlap days already examined in the 2-day set.

Kill switch: `python killswitch.py engage "reason"`, `release`, `status`. No strategy code imports it, and a test fails if one does. An unreadable state file counts as engaged.

### Optional: dspy prompt optimizer (paid)

```bash
pip install dspy anthropic
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
python optimize.py --data data/ethusdt_5m_30d         # dry run: prints the call budget and cost, sends nothing
python optimize.py --data data/ethusdt_5m_30d --yes   # 20 trials, 40 calls planned, hard cap 60
```

`run_loop.py --proposer dspy` uses it in every round, and it also waits for `--yes` (123 calls planned, cap 183). The model is `claude-opus-5-6` by default, which needs 30-day data retention on your Anthropic organization. Set `TERMINAL_MODEL=claude-fable-5-2` for Fable 5.2 and `TERMINAL_EFFORT` for effort (default `medium`). Server-side refusal fallbacks are on. The dry run's estimate: about $2.08 on Opus 5.6 or $4.16 on Fable 5.2 for one optimization.

## Results (from the scripts in this folder)

| | 2 days (Dec 21–22) | 30 days (Nov 21–Dec 20) |
|---|---|---|
| Bars: train / val / test (locked) | 345 / 115 / 116 | 5,184 / 1,728 / 1,728 |
| Buy & hold, train / val (fees in) | −3.00% / −1.42% | −11.98% / −2.92% |
| Loop: passed per round (18 ideas each) | 0, 0, 0 | 0, 0, 0 |
| Median distance to passing, rounds 1→3 | 1.84 → 1.22 → 1.02 | 16.12 → 15.53 → 13.75 |
| Ceiling: every parameter set on a fine grid | 1 / 3,048 | 0 / 3,048 |
| Same search on 10 random walks, passes | mean 46.7 (1–125) | mean 7.6 (0–38) |

- No candidate passed the gate, so paper execution stayed idle on both sets.
- The memory works: rounds 2 and 3 repeated none of round 1's ideas and moved closer to passing, but nothing cleared the gate.
- The only 2-day parameter set that passes (`zscore_54_1.5`, found by the ceiling sweep: train +0.11%, val +0.60%, 2 trades) fails 4 of 5 checks on 30 days (train −12.74%, val −0.68%, drawdown 5.64%). On 2 days, random walks pass the gate more often than real data does, so a 2-day pass can't be told apart from luck.
- No backtest, gate or dashboard has read the test window. Only the user unlocks it (`UNLOCK_TEST=1`).

## Where this differs from the guide

- **Data:** Kraken's API was blocked from the build machine. The bars come from Binance's public archive instead (sha256-checked daily files).
- **mem0:** not used. It needs an LLM and an embeddings API for each memory, and its telemetry is on by default. `memory.py` keeps the same lessons in a JSONL file instead.
- **Kronos:** cloned and read, not wired in. Its weights are on Hugging Face (blocked from the build machine), and the guide never uses it after cloning.
- **dspy:** built and tested with a fake client, never run for real. Its metric (gate passes on validation) can't score above 0 on the 30-day data, because no parameter set passes.
