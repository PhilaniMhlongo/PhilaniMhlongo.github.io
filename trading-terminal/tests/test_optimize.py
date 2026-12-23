"""Plumbing tests for optimize.py with a fake Claude client: no network, no money."""
import json
import re
from types import SimpleNamespace

import numpy as np
import pytest

dspy = pytest.importorskip("dspy")
import optimize  # noqa: E402

CANDIDATES = ('[{"family": "zscore", "params": {"window": 54, "entry": 1.5}}, '
              '{"family": "ema", "params": {"fast": 9, "slow": 21}}, {"family": "ema", "params": {"fast": 30, "slow": 20}}, '
              '{"family": "kronos", "params": {}}]')
FIELDS = {"candidates_json": CANDIDATES, "proposed_instruction": "Propose z-score candidates near window 54, entry 1.5.",
          "proposed_prefix_for_output_field": "Candidates JSON:"}


def answer(kw):
    """Fill in every output field the dspy adapter asked for, in its own tag format."""
    prompt = kw.get("system", "") + "\n".join(m["content"] for m in kw["messages"])
    asked = dict.fromkeys(re.findall(r"<(\w+)>\n\{\1\}\n</\1>", prompt))
    return "\n".join(f"<{f}>\n{FIELDS.get(f, 'ok')}\n</{f}>" for f in asked)


class FakeMessages:
    def __init__(self):
        self.calls = []

    def create(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(id=f"msg_{len(self.calls)}", model=kw["model"], stop_reason="end_turn",
                               content=[SimpleNamespace(type="text", text=answer(kw))],
                               usage=SimpleNamespace(input_tokens=1000, output_tokens=500))


def fake_client():
    return SimpleNamespace(beta=SimpleNamespace(messages=FakeMessages()))


@pytest.fixture
def dataset(tmp_path):
    rng = np.random.default_rng(1)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.003, 600)))
    bars = [{"timestamp": i * 300, "open": float(o), "high": float(max(o, c)) * 1.001, "low": float(min(o, c)) * 0.999,
             "close": float(c), "volume": 1.0} for i, (o, c) in enumerate(zip(np.r_[close[0], close[:-1]], close))]
    (tmp_path / "bars").mkdir()
    (tmp_path / "bars" / "train.json").write_text(json.dumps(bars[:400]))
    (tmp_path / "bars" / "val.json").write_text(json.dumps(bars[400:]))
    return tmp_path


def test_parse_keeps_only_valid_candidates():
    got = optimize.parse(CANDIDATES + "\n</candidates_json>", 12)
    assert got == [{"family": "zscore", "params": {"window": 54, "entry": 1.5}},
                   {"family": "ema", "params": {"fast": 9, "slow": 21}}]
    assert optimize.parse("no json here", 12) == []


def test_dry_run_sends_nothing(dataset, capsys):
    client = fake_client()
    assert optimize.optimize(str(dataset), yes=False, client=client) is None
    assert client.beta.messages.calls == []
    assert "dry run: nothing sent" in capsys.readouterr().out


def test_full_run_stays_inside_the_budget_and_saves_versions(dataset, tmp_path, monkeypatch):
    monkeypatch.setattr(optimize, "PROMPTS", tmp_path / "prompts")
    client = fake_client()
    record = optimize.optimize(str(dataset), yes=True, client=client)
    b = optimize.budget()
    assert b["trials"] <= optimize.MAX_TRIALS
    assert 0 < len(client.beta.messages.calls) <= b["hard_cap"]
    assert 0 < len(record["trials"]) <= optimize.MAX_TRIALS
    for kw in client.beta.messages.calls:  # current models reject sampling params
        assert "temperature" not in kw and "top_p" not in kw
        assert kw["fallbacks"] == "default" and kw["output_config"] == {"effort": optimize.EFFORT}
    assert (tmp_path / "prompts" / "v0.json").exists() and (tmp_path / "prompts" / "v1.json").exists()


def test_hard_cap_stops_calls():
    eng = optimize.ClaudeEngine(max_calls=1, client=fake_client())
    lm = optimize.ClaudeLM(eng)
    with dspy.context(lm=lm):
        optimize.proposer()(lessons="", families=optimize.families_text(), gate_rules="", n=2)
        with pytest.raises(Exception):
            optimize.proposer()(lessons="x", families=optimize.families_text(), gate_rules="", n=2)
    assert eng.calls == 1


def test_loop_with_dspy_proposer_waits_for_yes(tmp_path, monkeypatch, capsys):
    import run_loop

    def no_calls(*a, **k):
        raise AssertionError("a model client was built without --yes")
    monkeypatch.setattr(optimize.ClaudeEngine, "__init__", no_calls)
    assert run_loop.run(str(tmp_path), 3, 18, "dspy", 7, fresh=False, null_seeds=0) == {}
    out = capsys.readouterr().out
    assert "dry run: nothing sent" in out and "hard cap" in out
    assert not any(tmp_path.iterdir())  # nothing read, nothing written
