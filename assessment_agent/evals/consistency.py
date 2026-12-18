"""If the same submission is graded again, does the grade change, and what does each model cost?

Grades the strong and the weak submission of `hw1_sorting` `--runs` times with each model and reports, per
submission: mean total, standard deviation, range, how many runs landed within 5% of the maximum of the median,
per-criterion spread, mean time, and an *estimate* of tokens and cost. Tokens are estimated as characters / 4
(the vendors' real counts are not read), and prices are whatever you pass in; there is no built-in price list,
because prices change.

    python -m assessment_agent.evals.consistency --models claude-sonnet-5-5,claude-haiku-5-5 --runs 5 \\
        --price claude-sonnet-5-5=3,15 --price claude-haiku-5-5=1,5 --out consistency.json

`--price MODEL=INPUT,OUTPUT` is US dollars per million tokens.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics

from assessment_agent.agents.grader import build_grading_prompt, grade_submission, new_boundary, total_score

from . import provider_for, subjects

AGREE_WITHIN = 0.05  # runs within 5% of the maximum of the median total count as agreeing


class Metered:
    """Wraps a provider and records the size and time of each call."""

    def __init__(self, inner):
        self.inner, self.model_id = inner, getattr(inner, "model_id", "?")
        self.chars_in = self.chars_out = self.calls = self.latency_ms = 0

    async def complete_with_raw(self, prompt: str, *args, **kwargs):
        data, raw, latency = await self.inner.complete_with_raw(prompt, *args, **kwargs)
        self.calls += 1
        self.chars_in += len(prompt)
        self.chars_out += len(raw) if raw else len(json.dumps(data))
        self.latency_ms += latency
        return data, raw, latency


def _spread(values: list[float]) -> dict:
    return {
        "mean": round(statistics.fmean(values), 2),
        "stdev": round(statistics.stdev(values), 2) if len(values) > 1 else 0.0,
        "min": min(values),
        "max": max(values),
    }


def estimate_cost(meter: Metered, price: tuple[float, float] | None) -> dict:
    tokens_in, tokens_out = meter.chars_in // 4, meter.chars_out // 4
    cost = None if price is None else round((tokens_in * price[0] + tokens_out * price[1]) / 1_000_000, 4)
    return {"est_tokens_in": tokens_in, "est_tokens_out": tokens_out, "est_cost_usd": cost}


async def evaluate(provider, runs: int = 5, price: tuple[float, float] | None = None) -> dict:
    spec = subjects.spec()
    maximum = sum(c.max_points for c in spec.criteria)
    meter = Metered(provider)
    result: dict = {"model": meter.model_id, "runs": runs, "submissions": {}}
    for name, files in (("strong", subjects.strong()), ("weak", subjects.weak())):
        outcomes = [await grade_submission(spec, files, meter) for _ in range(runs)]
        graded = [o for o in outcomes if o.succeeded]
        if not graded:
            result["submissions"][name] = {"graded_runs": 0, "failed_runs": runs}
            continue
        totals = [total_score(o.criteria) for o in graded]
        median = statistics.median(totals)
        result["submissions"][name] = {
            "graded_runs": len(graded),
            "failed_runs": runs - len(graded),
            "max_points": maximum,
            "total": _spread(totals),
            "agree_with_median": round(sum(abs(t - median) <= AGREE_WITHIN * maximum for t in totals) / len(totals), 2),
            "criteria": {c.id: _spread([next(x.score for x in o.criteria if x.id == c.id) for o in graded]) for c in spec.criteria},
        }
    result["mean_seconds_per_grade"] = round(meter.latency_ms / max(meter.calls, 1) / 1000, 2)
    result["calls"] = meter.calls
    result.update(estimate_cost(meter, price))
    return result


def render(reports: list[dict]) -> str:
    lines = [f"{'model':<26}{'sub':<7}{'mean':>6}{'sd':>6}{'range':>10}{'agree':>7}{'sec':>6}{'est $':>8}"]
    for r in reports:
        for name, s in r["submissions"].items():
            if not s.get("graded_runs"):
                lines.append(f"{r['model']:<26}{name:<7}  every run failed")
                continue
            t = s["total"]
            cost = "n/a" if r["est_cost_usd"] is None else f"{r['est_cost_usd']:.3f}"
            lines.append(
                f"{r['model']:<26}{name:<7}{t['mean']:>6}{t['stdev']:>6}{str(t['min']) + '-' + str(t['max']):>10}"
                f"{s['agree_with_median']:>7.0%}{r['mean_seconds_per_grade']:>6}{cost:>8}"
            )
    lines.append("agree = share of runs within 5% of the maximum of the median. Tokens and cost are estimates (characters / 4).")
    return "\n".join(lines)


def _prices(items: list[str]) -> dict[str, tuple[float, float]]:
    out = {}
    for item in items or []:
        model, _, pair = item.partition("=")
        low, _, high = pair.partition(",")
        out[model] = (float(low), float(high))
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--models", required=True, help="comma-separated model ids")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--price", action="append", metavar="MODEL=IN,OUT")
    parser.add_argument("--out")
    args = parser.parse_args()
    prices = _prices(args.price)
    reports = [
        asyncio.run(evaluate(provider_for(m), args.runs, prices.get(m)))
        for m in args.models.split(",")
    ]
    print(render(reports))
    if args.out:
        with open(args.out, "w") as f:
            json.dump(reports, f, indent=2)


if __name__ == "__main__":
    main()
