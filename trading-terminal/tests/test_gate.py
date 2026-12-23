import gate

GOOD = {"train_ret": 0.5, "val_ret": 0.3, "val_dd": 0.8, "val_trades": 3}


def checks(**overrides):
    return [c for c, _ in gate.check({**GOOD, **overrides})]


def test_good_candidate_passes():
    assert gate.check(GOOD) == []
    assert gate.distance(GOOD) == 0


def test_every_failed_check_is_listed_not_only_the_first():
    assert checks(train_ret=-1, val_ret=-3, val_dd=2.0, val_trades=1) == [
        "train_return", "val_return", "val_drawdown", "val_trades"]


def test_boundaries():
    assert checks(train_ret=0.0) == ["train_return"]           # must be strictly > 0
    assert checks(val_ret=0.0) == ["val_return"]
    assert checks(train_ret=2.3, val_ret=0.3) == []             # gap exactly 2.0pp is allowed
    assert checks(train_ret=2.31, val_ret=0.3) == ["gap"]
    assert checks(val_dd=1.5) == [] and checks(val_dd=1.51) == ["val_drawdown"]
    assert checks(val_trades=2) == [] and checks(val_trades=1) == ["val_trades"]


def test_reasons_carry_the_numbers():
    (_, reason), = gate.check({**GOOD, "val_ret": -0.3})
    assert reason == "validation return -0.30% <= 0"


def test_thresholds_match_the_guide():
    assert gate.GATE == {"min_train_return_pct": 0.0, "min_val_return_pct": 0.0, "max_gap_pp": 2.0,
                         "max_val_drawdown_pct": 1.5, "min_val_trades": 2}
