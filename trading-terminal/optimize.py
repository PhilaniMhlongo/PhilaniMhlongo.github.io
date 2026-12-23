"""Prompt 6: dspy optimizes the prompt that proposes strategy candidates.

This is the only step that costs money: every trial calls a Claude model. By default it is a
dry run that prints the call budget and a cost estimate and sends nothing. --yes spends it.

    python optimize.py --data data/ethusdt_5m_2d          # budget and estimate only
    python optimize.py --data data/ethusdt_5m_2d --yes    # run it

Credentials: `ant auth login` or ANTHROPIC_API_KEY. Model and effort come from the environment:
TERMINAL_MODEL (default claude-opus-5-6) and TERMINAL_EFFORT (default medium).
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import dspy
from dspy.lm15 import Message, Response, TextPart, Usage

import engine
import gate
import memory

MODEL = os.environ.get("TERMINAL_MODEL", "claude-opus-5-6")
EFFORT = os.environ.get("TERMINAL_EFFORT", "medium")
PRICES = {  # USD per million tokens (input, output), Anthropic API list prices, Dec 2026
    "claude-fable-5-2": (8.0, 40.0), "claude-opus-5-6": (4.0, 20.0),
    "claude-sonnet-5-6": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50)}
BREADTH, DEPTH = 5, 4                 # COPRO: 5 instructions per round x 4 rounds = 20 trials
MAX_TRIALS = 20
TOKENS_PER_CALL = (3_000, 2_000)      # rough input / output per call, thinking included
PER_PROPOSAL = 12                     # candidates the model proposes per call
PROMPTS = Path(__file__).parent / "prompts"


class BudgetExhausted(RuntimeError):
    pass


class ClaudeEngine:
    """dspy engine that calls Claude through the official anthropic SDK and stops at a hard call cap."""

    def __init__(self, model: str = MODEL, effort: str = EFFORT, max_calls: int = 0, client=None):
        if client is None:
            import anthropic
            client = anthropic.Anthropic()  # ANTHROPIC_API_KEY, or an `ant auth login` profile
        self.client, self.model, self.effort, self.max_calls = client, model, effort, max_calls
        self.calls = self.input_tokens = self.output_tokens = self.refusals = 0
        self.last_system = ""

    def complete(self, request):
        if self.calls >= self.max_calls:
            raise BudgetExhausted(f"hard cap of {self.max_calls} model calls reached")
        self.calls += 1
        system = request.system if isinstance(request.system, str) else "".join(
            getattr(p, "text", "") for p in request.system or ())
        messages = [{"role": m.role, "content": "".join(p.text for p in m.parts if isinstance(p, TextPart))}
                    for m in request.messages]
        self.last_system = system
        extra = {"system": system} if system else {}
        # No temperature/top_p: current Claude models reject sampling parameters.
        resp = self.client.beta.messages.create(
            model=self.model, max_tokens=request.config.max_tokens or 16000, messages=messages,
            output_config={"effort": self.effort},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",  # rerun a refused request on a fallback model
            **extra)
        self.input_tokens += resp.usage.input_tokens
        self.output_tokens += resp.usage.output_tokens
        if resp.stop_reason == "refusal":
            self.refusals += 1
        finish = {"refusal": "content_filter", "max_tokens": "length"}.get(resp.stop_reason, "stop")
        text = "".join(b.text for b in resp.content if b.type == "text")
        return Response(id=resp.id, model=resp.model, message=Message.assistant([TextPart(text)]), finish_reason=finish,
                        usage=Usage(input_tokens=resp.usage.input_tokens, output_tokens=resp.usage.output_tokens,
                                    total_tokens=resp.usage.input_tokens + resp.usage.output_tokens))

    def close(self):
        pass

    def cost(self) -> float:
        p_in, p_out = PRICES.get(self.model, (float("nan"), float("nan")))
        return (self.input_tokens * p_in + self.output_tokens * p_out) / 1e6


class ClaudeLM(dspy.BaseLM):
    def __init__(self, engine_: ClaudeEngine):
        self.claude = engine_
        super().__init__(engine_.model, model_type="chat", temperature=None, max_tokens=16000, cache=False, engine=engine_)


class ProposeCandidates(dspy.Signature):
    """Propose new long-only strategy candidates for a backtest on 5-minute crypto bars.
    Use only the allowed families and parameter ranges. Never repeat a parameter set from the
    lessons; use the failed checks and their numbers to choose better ones."""

    lessons: str = dspy.InputField(desc="blocked candidates: failed gate checks and the numbers behind them")
    families: str = dspy.InputField(desc="allowed strategy families and parameter ranges")
    gate_rules: str = dspy.InputField(desc="checks a candidate must pass on train and validation")
    n: int = dspy.InputField(desc="number of candidates to propose")
    candidates_json: str = dspy.OutputField(desc='JSON list, e.g. [{"family": "ema", "params": {"fast": 9, "slow": 21}}]')


def families_text() -> str:
    return "\n".join(f"{fam}: " + ", ".join(f"{k} in [{lo}, {hi}] step {step}" for k, (lo, hi, step) in spec["space"].items())
                     + (" (fast < slow)" if fam == "ema" else "") for fam, spec in engine.FAMILIES.items())


def gate_text() -> str:
    return "; ".join(f"{k}={v}" for k, v in gate.GATE.items())


def lessons_text(lessons: list[dict], limit: int = 40) -> str:
    """The closest-to-passing lessons plus a summary, so the prompt stays bounded as memory grows."""
    return memory.summary(lessons) + "\n" + memory.render(sorted(lessons, key=gate.distance)[:limit])


def parse(text: str, n: int) -> list[dict]:
    try:  # first JSON list in the text; anything after it is ignored
        items, _ = json.JSONDecoder().raw_decode(text[text.index("["):])
    except ValueError:
        return []
    out = []
    for it in items[:n] if isinstance(items, list) else []:
        fam, p = (it.get("family"), it.get("params")) if isinstance(it, dict) else (None, None)
        if fam not in engine.FAMILIES or not isinstance(p, dict):
            continue
        try:
            p = {k: (round(float(p[k]), 1) if isinstance(step, float) else int(p[k]))
                 for k, (_, _, step) in engine.FAMILIES[fam]["space"].items()}
        except (KeyError, TypeError, ValueError):
            continue
        if engine.is_valid(fam, p):
            out.append({"family": fam, "params": p})
    return out


def make_example(lessons: list[dict]) -> dspy.Example:
    return dspy.Example(lessons=lessons_text(lessons), families=families_text(), gate_rules=gate_text(), n=PER_PROPOSAL,
                        tested=sorted(memory.blocked_keys(lessons))).with_inputs("lessons", "families", "gate_rules", "n")


def scores(cands: list[dict], tested: set[str], bars, n_train: int) -> tuple[float, float]:
    """(train score, validation score): share of the requested candidates that are new and pass
    the train-only checks / the full gate. The optimizer climbs the validation score."""
    new = [c for c in cands if memory.key(c["family"], c["params"]) not in tested]
    res = gate.apply([engine.evaluate(c, bars, n_train) for c in new])
    g = gate.GATE
    train_ok = sum(r["train_ret"] > g["min_train_return_pct"] and r["train_dd"] <= g["max_val_drawdown_pct"]
                   and r["train_trades"] >= g["min_val_trades"] for r in res)
    return train_ok / PER_PROPOSAL, sum(r["verdict"] == "PASS" for r in res) / PER_PROPOSAL


def budget() -> dict:
    trials = BREADTH * DEPTH
    planned = 1 + (BREADTH - 1) + trials + (DEPTH - 1) * BREADTH  # baseline + seed instructions + evaluations + new instructions
    return {"trials": trials, "planned_calls": planned, "hard_cap": planned + planned // 2}  # headroom for parse retries


def estimate(calls: int, model: str) -> float:
    p_in, p_out = PRICES.get(model, (float("nan"), float("nan")))
    return calls * (TOKENS_PER_CALL[0] * p_in + TOKENS_PER_CALL[1] * p_out) / 1e6


def latest_prompt() -> dict | None:
    versions = sorted(PROMPTS.glob("v*.json"), key=lambda p: int(p.stem[1:]))
    return json.loads(versions[-1].read_text()) if versions else None


def proposer(instructions: str | None = None) -> dspy.Predict:
    sig = ProposeCandidates.with_instructions(instructions) if instructions else ProposeCandidates
    return dspy.Predict(sig)


def propose(lessons: list[dict], n: int, lm: ClaudeLM | None = None) -> list[dict]:
    """One model call with the best saved prompt. Used by run_loop.py --proposer dspy."""
    lm = lm or ClaudeLM(ClaudeEngine(max_calls=1))
    saved = latest_prompt()
    with dspy.context(lm=lm):
        pred = proposer(saved["instructions"] if saved else None)(
            lessons=lessons_text(lessons), families=families_text(), gate_rules=gate_text(), n=n)
    return parse(pred.candidates_json, n)


def optimize(data_dir: str, yes: bool = False, client=None) -> dict | None:
    b = budget()
    assert b["trials"] <= MAX_TRIALS, "trial budget above the 20-trial limit"
    print(f"model {MODEL} (effort {EFFORT}) | COPRO breadth {BREADTH} x depth {DEPTH} = {b['trials']} trials (limit {MAX_TRIALS})")
    print(f"model calls: {b['planned_calls']} planned, hard cap {b['hard_cap']}")
    for m in dict.fromkeys([MODEL, "claude-opus-5-6", "claude-fable-5-2"]):
        print(f"  rough cost on {m}: ${estimate(b['planned_calls'], m):.2f} planned, ${estimate(b['hard_cap'], m):.2f} at the cap"
              f" (~{TOKENS_PER_CALL[0]:,} in / {TOKENS_PER_CALL[1]:,} out tokens per call)")
    rounds = Path(data_dir, "rounds.json")
    if rounds.exists():
        ceil = json.loads(rounds.read_text())["ceiling"]
        print(f"ceiling on this data: {ceil['passed']} of {ceil['searched']} parameter sets pass the gate"
              + (", so no prompt can score above 0" if not ceil["passed"] else ""))
    if not yes:
        print("dry run: nothing sent. Re-run with --yes to spend it.")
        return None

    lessons = memory.load(data_dir)
    bars, n_train = engine.load_bars(data_dir)
    claude = ClaudeEngine(max_calls=b["hard_cap"], client=client)
    lm = ClaudeLM(claude)
    trainset = [make_example(lessons)]
    log: list[dict] = []

    def metric(example, pred, trace=None):
        tr, va = scores(parse(pred.candidates_json, example.n), set(example.tested), bars, n_train)
        log.append({"trial": len(log) + 1, "train": tr, "val": va, "instructions": claude.last_system[:400]})
        print(f"  trial {len(log):>2}: train {tr:.2f} | validation {va:.2f}")
        return va

    baseline_tr, baseline_va = None, None
    with dspy.context(lm=lm):
        base = proposer()(**trainset[0].inputs().toDict())
        baseline_tr, baseline_va = scores(parse(base.candidates_json, PER_PROPOSAL), set(trainset[0].tested), bars, n_train)
        print(f"  baseline prompt: train {baseline_tr:.2f} | validation {baseline_va:.2f}")
        try:
            best = dspy.COPRO(metric=metric, breadth=BREADTH, depth=DEPTH, init_temperature=1.0).compile(
                proposer(), trainset=trainset, eval_kwargs={"num_threads": 1, "display_progress": False})
        except BudgetExhausted as err:
            print(f"stopped: {err}. Nothing saved.")
            return None

    best_tr = max((t["train"] for t in log), default=0.0)
    best_va = max((t["val"] for t in log), default=0.0)
    overfit = best_tr > baseline_tr and best_va <= baseline_va
    if overfit:
        print("FLAG: overfitting - the train score improved but the validation score did not")

    PROMPTS.mkdir(exist_ok=True)
    prev = latest_prompt()
    version = (prev["version"] + 1) if prev else 1
    if not prev:
        (PROMPTS / "v0.json").write_text(json.dumps({"version": 0, "instructions": ProposeCandidates.instructions,
                                                     "train": baseline_tr, "val": baseline_va}, indent=1))
    record = {"version": version, "instructions": best.signature.instructions, "model": MODEL, "effort": EFFORT,
              "train": best_tr, "val": best_va, "baseline": {"train": baseline_tr, "val": baseline_va},
              "overfit_flag": overfit, "calls": claude.calls, "input_tokens": claude.input_tokens,
              "output_tokens": claude.output_tokens, "refusals": claude.refusals, "cost_usd": claude.cost(), "trials": log}
    (PROMPTS / f"v{version}.json").write_text(json.dumps(record, indent=1))
    print(f"saved prompts/v{version}.json (previous: v{version - 1}) | {claude.calls} calls, "
          f"{claude.input_tokens:,} in / {claude.output_tokens:,} out tokens, ~${claude.cost():.2f}")
    return record


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", default="data/ethusdt_5m_2d")
    ap.add_argument("--yes", action="store_true", help="actually call the model and spend money")
    args = ap.parse_args()
    optimize(args.data, yes=args.yes)


if __name__ == "__main__":
    main()
