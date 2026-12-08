"""Baseline vs optimised benchmark.  Run:  python -m benchmarks.benchmark

Measures, with the offline PolicyModel (no API key):
  1. Input tokens sent to the model per case (ESTIMATED: characters / 4, no tokenizer).
  2. Latency for a single case, a turn with parallel lookups, and a batch of cases.
     The mock tools are in-memory and take microseconds, so the benchmark adds a
     simulated delay to every tool call and model call to stand in for a real DB/API
     and LLM. The delays are printed with the results. It also reports the same
     runs with no simulated delay, where there is nothing to gain from concurrency.
  3. Cache hit rate when the same queries are repeated.
  4. Decision equality: same tools, same arguments, same outcome, same reply.

Results are written to benchmarks/results.md.
"""

import argparse
import contextlib
import json
import platform
import re
import statistics
import sys
import time
from pathlib import Path

from resolution_agent import database as db
from resolution_agent import dispatcher
from resolution_agent.agent import run_agent, run_batch
from resolution_agent.cache import TTLCache
from resolution_agent.models import PolicyModel, ScriptedModel

SCENARIOS = {
    "exchange (ORD-1001)": "Hi, my headphones from order ORD-1001 arrived with a cracked headband. Can you help?",
    "refund, no stock (ORD-1002)": "The kettle I got in order ORD-1002 has a broken glass jug. Please sort this out.",
    "refund, ineligible (ORD-1003)": "My smartwatch from ORD-1003 stopped charging and the strap is torn.",
    "invalid ID (ORD-9999)": "My order ORD-9999 arrived damaged, what can you do?",
    "refund, final sale (ORD-1004)": "The clearance speaker from ORD-1004 arrived with a dead battery.",
}

_REF = re.compile(r"\b(RFD|NTF)-[0-9A-F]{8}\b")


def est_tokens(obj) -> int:
    """Rough offline estimate: ~4 characters per token for English/JSON."""
    text = obj if isinstance(obj, str) else json.dumps(obj)
    return (len(text) + 3) // 4


class MeteredModel:
    """Wraps a model: records estimated input tokens per call and adds simulated latency."""

    def __init__(self, inner, delay: float = 0.0):
        self.inner, self.delay = inner, delay
        self.input_tokens = 0
        self.calls = 0

    def generate(self, system, messages, tools):
        self.calls += 1
        self.input_tokens += est_tokens(system) + est_tokens(tools) + est_tokens(messages)
        if self.delay:
            time.sleep(self.delay)
        return self.inner.generate(system, messages, tools)


@contextlib.contextmanager
def tool_delay(seconds: float):
    """Temporarily make every registered tool take `seconds` (simulated I/O)."""
    original = dict(dispatcher.TOOL_REGISTRY)
    if seconds:
        for name, fn in original.items():
            def slow(*a, _fn=fn, **kw):
                time.sleep(seconds)
                return _fn(*a, **kw)
            dispatcher.TOOL_REGISTRY[name] = slow
    try:
        yield
    finally:
        dispatcher.TOOL_REGISTRY.clear()
        dispatcher.TOOL_REGISTRY.update(original)


def fingerprint(result) -> dict:
    """Everything that makes up a decision, with random references masked."""
    mask = lambda v: json.loads(_REF.sub(r"\1-X", json.dumps(v)))
    names = [n for n, _, _ in result.tool_calls]
    outcome = ("escalated" if result.escalated else "refund" if "process_refund" in names
               else "exchange" if "send_notification" in names else "none")
    return {"tools": mask([[n, a] for n, a, _ in result.tool_calls]), "outcome": outcome,
            "escalated": result.escalated, "reply": mask(result.final_answer)}


def timed(fn, repeats):
    samples = []
    for _ in range(repeats):
        db.reset()
        t0 = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - t0)
    return statistics.median(samples)


def parallel_script():
    """One turn asks for three independent lookups, the next for three stock checks."""
    lookups = [{"type": "tool_use", "name": "lookup_order", "input": {"order_id": o}}
               for o in ("ORD-1001", "ORD-1002", "ORD-1003")]
    stock = [{"type": "tool_use", "name": "check_inventory", "input": {"item_id": i}}
             for i in ("SKU-HEADPHONES-01", "SKU-KETTLE-02", "SKU-WATCH-03")]
    return ScriptedModel([lookups, stock, [{"type": "text", "text": "Checked all three orders."}]])


def bench(tool_s: float, model_s: float, repeats: int, batch_size: int, workers: int) -> dict:
    out = {}
    with tool_delay(tool_s):
        msg = SCENARIOS["refund, no stock (ORD-1002)"]
        out["single"] = (
            timed(lambda: run_agent(msg, MeteredModel(PolicyModel(), model_s)), repeats),
            timed(lambda: run_agent(msg, MeteredModel(PolicyModel(), model_s), optimised=True,
                                    cache=TTLCache()), repeats),
        )
        out["parallel"] = (
            timed(lambda: run_agent("Check ORD-1001, ORD-1002, ORD-1003",
                                    MeteredModel(parallel_script(), model_s)), repeats),
            timed(lambda: run_agent("Check ORD-1001, ORD-1002, ORD-1003",
                                    MeteredModel(parallel_script(), model_s), optimised=True,
                                    max_workers=workers), repeats),
        )
        batch = [list(SCENARIOS.values())[i % len(SCENARIOS)] for i in range(batch_size)]
        out["batch"] = (
            timed(lambda: run_batch(batch, MeteredModel(PolicyModel(), model_s)), repeats),
            timed(lambda: run_batch(batch, MeteredModel(PolicyModel(), model_s), optimised=True,
                                    cache=TTLCache(), max_workers=workers), repeats),
        )
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tool-delay-ms", type=float, default=50)
    ap.add_argument("--model-delay-ms", type=float, default=200)
    ap.add_argument("--repeats", type=int, default=5)
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--cache-repeats", type=int, default=5)
    ap.add_argument("--out", default=str(Path(__file__).with_name("results.md")))
    args = ap.parse_args(argv)

    # 1. Tokens + 4. decision equality
    rows, equal_all = [], True
    for name, msg in SCENARIOS.items():
        fps, toks = [], []
        for opt, cache in ((False, None), (True, None), (True, TTLCache())):
            db.reset()
            m = MeteredModel(PolicyModel())
            r = run_agent(msg, m, optimised=opt, cache=cache)
            fps.append(fingerprint(r))
            toks.append((m.input_tokens, m.calls))
        same = fps[0] == fps[1] == fps[2]
        equal_all &= same
        rows.append((name, toks[0], toks[1], fps[0]["outcome"], same))
    tok_base = sum(t[1][0] for t in rows)
    tok_opt = sum(t[2][0] for t in rows)

    # 3. Cache hit rate on repeated queries (shared cache, no reset between repeats)
    db.reset()
    cache = TTLCache()
    per = {}
    for _ in range(args.cache_repeats):
        for name, msg in SCENARIOS.items():
            h0, m0 = cache.hits, cache.misses
            run_agent(msg, PolicyModel(), optimised=True, cache=cache)
            ph, pm = per.get(name, (0, 0))
            per[name] = (ph + cache.hits - h0, pm + cache.misses - m0)

    # 2. Latency
    sim = bench(args.tool_delay_ms / 1000, args.model_delay_ms / 1000, args.repeats, args.batch_size, args.workers)
    raw = bench(0, 0, args.repeats, args.batch_size, args.workers)

    ms = lambda s: f"{s * 1000:.1f} ms"
    lines = [
        "# Benchmark results: baseline vs optimised",
        "",
        f"Generated by `python -m benchmarks.benchmark` on Python {platform.python_version()} "
        f"({platform.system()}). Model: offline `PolicyModel`, no API key.",
        "",
        "## 1. Input tokens per case (estimated)",
        "",
        "**Estimate, not a tokenizer count:** characters ÷ 4 over system prompt + tool schemas + "
        "message history, summed over every model call in the case. The optimised path makes the "
        "same number of model calls, so the saving comes from a shorter prompt, shorter schemas "
        "and pruned, compact tool results.",
        "",
        "| Scenario | Model calls | Baseline tokens | Optimised tokens | Change |",
        "|---|---|---|---|---|",
    ]
    for name, b, o, _, _ in rows:
        lines.append(f"| {name} | {b[1]} | {b[0]:,} | {o[0]:,} | {100 * (o[0] - b[0]) / b[0]:+.1f}% |")
    lines += [f"| **Total** | | **{tok_base:,}** | **{tok_opt:,}** | "
              f"**{100 * (tok_opt - tok_base) / tok_base:+.1f}%** |", ""]

    lines += [
        "## 2. Latency (median of %d runs)" % args.repeats,
        "",
        f"**Simulated delays:** {args.tool_delay_ms:g} ms per tool call (stands in for a DB/API) and "
        f"{args.model_delay_ms:g} ms per model call (stands in for an LLM round-trip). "
        f"Concurrency: {args.workers} workers. These are assumptions, not measurements of a real backend.",
        "",
        "| Run | Baseline | Optimised | Speed-up |",
        "|---|---|---|---|",
    ]
    labels = {
        "single": "Single case (ORD-1002 refund, cold cache)",
        "parallel": "One case, turns with 3 independent lookups + 3 stock checks",
        "batch": f"Batch of {args.batch_size} cases",
    }
    for k, label in labels.items():
        b, o = sim[k]
        lines.append(f"| {label} | {ms(b)} | {ms(o)} | {b / o:.2f}× |")
    lines += ["", "Same runs with **no simulated delay** (in-memory tools, offline model):", "",
              "| Run | Baseline | Optimised | Speed-up |", "|---|---|---|---|"]
    for k, label in labels.items():
        b, o = raw[k]
        lines.append(f"| {label} | {ms(b)} | {ms(o)} | {b / o:.2f}× |")
    lines += ["", "With in-memory tools there is no I/O to overlap, so thread overhead can make the "
              "optimised path slower. The gain only appears when tool or model calls actually wait.", ""]

    th = sum(h for h, _ in per.values())
    tm = sum(m for _, m in per.values())
    lines += [
        "## 3. Cache hit rate on repeated queries",
        "",
        f"Each scenario asked {args.cache_repeats} times with one shared TTL cache "
        "(`lookup_order` and `check_inventory` only; successful results only; "
        "`process_refund` invalidates the order's entry).",
        "",
        "| Scenario | Hits | Misses | Hit rate |",
        "|---|---|---|---|",
    ]
    for name, (h, m) in per.items():
        lines.append(f"| {name} | {h} | {m} | {100 * h / (h + m):.0f}% |" if h + m else f"| {name} | 0 | 0 | n/a |")
    lines += [f"| **All** | **{th}** | **{tm}** | **{100 * th / (th + tm):.0f}%** |", "",
              "Why it differs by scenario: an exchange only reads, so every repeat after the first is "
              "served from cache. The first refund invalidates the order entry, so the next repeat looks the "
              "order up again; later repeats are refused as ALREADY_REFUNDED (no new refund, no invalidation) "
              "and are served from cache. An unknown order ID is an error and is never cached.", ""]

    lines += [
        "## 4. Decision equality",
        "",
        "For each scenario: baseline, optimised without cache and optimised with cache must make the "
        "same tool calls with the same arguments, reach the same outcome and give the same reply "
        "(random `RFD-`/`NTF-` references masked).",
        "",
        "| Scenario | Outcome | Identical |",
        "|---|---|---|",
    ]
    for name, _, _, outcome, same in rows:
        lines.append(f"| {name} | {outcome} | {'yes' if same else 'NO'} |")
    lines += ["", f"**All identical: {'yes' if equal_all else 'NO'}**", ""]

    text = "\n".join(lines)
    Path(args.out).write_text(text)
    print(text)
    return 0 if equal_all else 1


if __name__ == "__main__":
    sys.exit(main())
