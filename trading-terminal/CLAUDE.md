# Rules for this project
- Paper trading only. Never place real orders.
- No look-ahead: a decision at bar t may use only bars <= t.
- Fees: 2 bps per side on every trade, always.
- The test window is locked. Never read it until I say "unlock test".
- Every performance claim must come from a script you ran. Print the numbers.
- If something is uncertain, say so instead of guessing.

# How the code enforces them
- There are no exchange keys or broker connections anywhere. `paper.py` only simulates fills on bars it is given.
- Signals use bars up to the close of bar t and fill at the open of bar t+1 (`engine.py`). `tests/test_engine.py` proves it.
- `FEE_BPS` lives in `engine.py`. Tests prove it is charged on every fill.
- The test window is only readable through `fetch_data.load_window(..., "test")` with `UNLOCK_TEST=1`. No other file may name `test.locked.json`; `tests/test_lock.py` checks.
- Gate thresholds live in the `GATE` block at the top of `gate.py`. Never loosen them to get passes. All blocked is a valid result.
- `optimize.py` and `run_loop.py --proposer dspy` cost money. Both print their call budget and refuse to call a model without `--yes`.

# Commands
```
python fetch_data.py --days 2                   # real 5m ETHUSDT bars -> data/ethusdt_5m_2d
python run_loop.py --data data/ethusdt_5m_2d    # 3 rounds: memory, propose, backtest, gate, remember
python build_dashboard.py --data data/ethusdt_5m_2d
python -m pytest -q
```
