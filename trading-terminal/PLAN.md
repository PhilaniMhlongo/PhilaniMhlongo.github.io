# Plan: self-improving paper trading terminal

Built from the guide's nine prompts, adapted to what actually runs. Read with `CLAUDE.md`.

## The three repos

### Kronos (shiyu-coder/Kronos, MIT): forecasting
- Decoder-only foundation model for OHLCV candles. Open weights on Hugging Face: Kronos-mini (4.1M params, context 2048), Kronos-small (24.7M, 512), Kronos-base (102.3M, 512). Kronos-large is not released.
- Entry points: `KronosTokenizer.from_pretrained(...)`, `Kronos.from_pretrained(...)`, `KronosPredictor(model, tokenizer, max_context=512).predict(df, x_timestamp, y_timestamp, pred_len, T, top_p, sample_count)`, which returns a DataFrame of open/high/low/close/volume/amount.
- Needs torch >= 2.0 and huggingface_hub.
- Not stated in the README: accuracy on crypto or on 5-minute bars.
- **Status: not built.** The weights are on huggingface.co, which the build sandbox can't reach, and the guide never wires Kronos into any prompt after Prompt 1. Planned shape: a third family `kronos`, long only when the forecast close beats the last close by more than round-trip fees, sent through the same gate.

### dspy (stanfordnlp/dspy, MIT): prompt optimization
- Define an LM step as a signature/module, give a metric, and an optimizer searches for better instructions.
- Entry points used: `dspy.Signature`, `dspy.Predict`, `dspy.BaseLM` with a custom engine (the 3.5 LM API), `dspy.COPRO(metric, breadth, depth).compile(student, trainset=...)`.
- **Status: built** (`optimize.py`). Calls Claude through the official `anthropic` SDK. Needs credentials and costs money per trial, so it is capped at 20 trials and is a dry run unless given `--yes`.

### mem0 (mem0ai/mem0, Apache-2.0): memory of failed ideas
- Memory layer for agents: a vector store plus an LLM step that extracts and merges memories.
- Defaults per the README: requires an LLM (OpenAI by default) and OpenAI embeddings. Telemetry is on by default (`MEM0_TELEMETRY`).
- **Status: not used, on purpose.** Lessons here are structured records (family, params, failed check, numbers). The proposer needs exact lookups ("was this exact parameter set already blocked?"), not semantic search, and mem0's LLM step can merge or rewrite memories and lose the numbers. `memory.py` keeps the interface the guide asks for on a JSONL file: exact, free, readable. Swapping mem0 in touches only `memory.py`.

## Data flow
```
Binance public archive: real 5m bars, sha256-checked
        | fetch_data.py: sort, dedupe, gap check, split by time
        v
  train 60% | validation 20% | test 20% LOCKED (unreadable without UNLOCK_TEST=1)
        v
  proposer --> candidates (EMA cross, z-score) --> engine.py backtest
     ^                                       (signal at close t, fill at open t+1, 2 bps/side)
     |                                                  v
  lessons.jsonl <-- memory.py <-- BLOCK + reason <-- gate.py (4 checks, all must pass)
     |                                                  | PASS
     +--> optimize.py (dspy, optional, paid)            v
                                   paper.py: limit orders, stops, daily loss cap, kill switch
                                                        v
                                                  dashboard.html
```

## Files
| File | Job |
|---|---|
| `fetch_data.py` | Fetch bars, clean, report gaps, split 60/20/20 by time, guard the test window |
| `engine.py` | Two strategy families and the backtest |
| `gate.py` | Four checks, thresholds in one block, PASS or BLOCK with every failed check |
| `memory.py` | One lesson per blocked candidate, read before every round |
| `optimize.py` | dspy proposer and COPRO optimizer with a hard call cap |
| `run_loop.py` | N rounds end to end, plus a search-space ceiling check |
| `killswitch.py` | Kill switch in its own module; strategy code never imports it |
| `paper.py` | Paper execution on forward bars for strategies that passed the gate |
| `build_dashboard.py` | Writes a self-contained `dashboard.html` |
| `tests/` | Look-ahead, fees, fills, gate, lock and kill switch tests |

## Risks
- **Look-ahead.** Indicators are causal; fills are at the next open. Tested by truncation (a signal at t can't change when later bars change) and by the guide's shift test.
- **Overfitting.** Every round that searches parameters against validation spends validation's honesty. dspy optimizing "candidates that pass on validation" is validation tuning by definition. Only the locked test window, opened once, can say whether anything is real.
- **Gate thresholds are absolute** (2 pp gap, 1.5% drawdown), so the same gate gets stricter as windows get longer.
- **Two days of 5m bars** proves the pipeline, not a strategy.
- **API keys:** none in code. dspy reads credentials from the environment.
- **Cost:** dspy is the only paid step. Everything else runs locally for free.

## Open questions (defaults picked so the build could proceed)
1. Asset: ETHUSDT on Binance. The guide used ETH/USD on Kraken. Any Binance spot symbol works via `--symbol`.
2. Data source: Kraken's API is blocked in the build sandbox and caps a call at 720 bars; Binance's archive has months of history.
3. Paper mode runs only on bars newer than the dataset, so it never touches train, validation or test.
4. Unlocking the test window is your call, after Prompt 9.
