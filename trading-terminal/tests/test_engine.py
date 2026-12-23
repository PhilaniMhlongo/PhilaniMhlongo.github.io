import numpy as np
import pytest

import engine

RNG = np.random.default_rng(7)


def random_walk(n=800, seed=7):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.004, n)))
    opens = np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.0005, n))
    return opens, close


@pytest.mark.parametrize("cand", engine.grid(), ids=lambda c: engine.name(c["family"], c["params"]))
def test_signal_uses_only_past_bars(cand):
    """A signal at bar t must not change when bars after t are removed or rewritten."""
    _, close = random_walk()
    full = engine.signal(cand["family"], cand["params"], close)
    for t in (60, 150, 333, 600, 799):
        assert engine.signal(cand["family"], cand["params"], close[: t + 1])[t] == full[t]
        future = close.copy()
        future[t + 1:] *= RNG.uniform(0.5, 1.5, len(close) - t - 1)
        assert np.array_equal(engine.signal(cand["family"], cand["params"], future)[: t + 1], full[: t + 1])


def test_shifting_signals_one_bar_later_changes_results():
    opens, close = random_walk()
    changed = 0
    for cand in engine.grid():
        sig = engine.signal(cand["family"], cand["params"], close)
        if sig.sum() == 0:
            continue
        _, net = engine.backtest(opens, sig)
        _, net_late = engine.backtest(opens, np.r_[0.0, sig[:-1]])
        changed += not np.allclose(net, net_late)
    assert changed > 0


def test_fill_is_at_next_open():
    opens = np.array([100.0, 100.0, 110.0, 121.0, 121.0])
    sig = np.array([1.0, 1.0, 0.0, 0.0, 0.0])  # decided at close of bars 0-1, so held from open 1 to open 3
    pos, net = engine.backtest(opens, sig)
    fee = engine.FEE_BPS / 1e4
    assert pos.tolist() == [0.0, 1.0, 1.0, 0.0]
    assert np.prod(1 + net) - 1 == pytest.approx(1.1 * 1.1 * (1 - fee) ** 2 - 1)


def test_fees_are_charged_on_every_fill():
    opens = np.full(10, 100.0)
    sig = np.array([0, 1, 1, 0, 0, 1, 0, 0, 0, 0], dtype=float)  # two round trips on a flat price
    fee = engine.FEE_BPS / 1e4
    assert engine.FEE_BPS == 2.0
    _, net = engine.backtest(opens, sig)
    assert np.prod(1 + net) - 1 == pytest.approx((1 - fee) ** 4 - 1)
    _, free = engine.backtest(opens, sig, fee_bps=0)
    assert np.prod(1 + free) - 1 == pytest.approx(0.0)


def test_open_position_is_closed_and_charged_at_the_end():
    opens = np.full(6, 100.0)
    _, net = engine.backtest(opens, np.ones(6))
    assert np.prod(1 + net) - 1 == pytest.approx((1 - engine.FEE_BPS / 1e4) ** 2 - 1)


def reference_backtest(opens, sig, fee_bps):
    """Slow, obvious loop used to cross-check the vectorized engine."""
    fee, held, out, last = fee_bps / 1e4, 0.0, [], len(opens) - 2
    for k in range(last + 1):
        equity = 1.0
        want = sig[k - 1] if k > 0 else 0.0  # decided at the close of bar k-1
        if want != held:                      # filled at open k
            equity *= 1 - fee
            held = want
        equity *= 1 + held * (opens[k + 1] / opens[k] - 1)
        if k == last and held:                # forced exit at the final open
            equity *= 1 - fee
        out.append(equity - 1)
    return np.array(out)


def test_vectorized_engine_matches_reference_loop():
    opens, close = random_walk(500, seed=3)
    for cand in engine.grid():
        sig = engine.signal(cand["family"], cand["params"], close)
        _, net = engine.backtest(opens, sig)
        assert np.allclose(net, reference_backtest(opens, sig, engine.FEE_BPS))


def test_window_stats_count_entries_and_drawdown():
    pos = np.array([0, 1, 1, 0, 1, 0], dtype=float)
    net = np.array([0.0, 0.10, -0.20, 0.0, 0.05, 0.0])
    s = engine.window_stats(pos, net, 0, 6)
    assert s["trades"] == 2
    assert s["dd"] == pytest.approx(20.0)
    # a position carried into a window is not a new entry there
    assert engine.window_stats(pos, net, 2, 6)["trades"] == 1
