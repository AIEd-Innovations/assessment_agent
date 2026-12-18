"""How close are the grader's scores to an instructor's, on the same submissions?

This is the evaluation that matters most and the one that needs data only an instructor has. Give it a folder:

    labels.csv                       submission,criterion_id,instructor_score   (one row per criterion)
    submissions/<submission>/...     the files that submission handed in (any text files)

and the id of the assignment they were graded against (its spec supplies the criteria and maximum points).

    ANTHROPIC_API_KEY=... python -m assessment_agent.evals.accuracy --data my_labels --assignment hw1_sorting \\
        --model claude-sonnet-5-5 --runs 3 --out accuracy.json

It reports, for the total and for each criterion: mean absolute error in points, mean bias (grader minus
instructor; positive means the grader is more generous), and the share within 10% of the maximum; for the total
also the correlation and the largest disagreements, which are the ones worth reading. With `--runs` above 1 each
submission is graded several times and the mean is compared.

`evals/data/example/` holds SYNTHETIC data, invented to show the format. It is not anyone's real grades and says
nothing about the grader. Do not put real student work in this repository: keep real label folders elsewhere.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import statistics
from collections import defaultdict
from pathlib import Path

from assessment_agent.agents.grader import grade_submission
from assessment_agent.models import SubmissionFile
from assessment_agent.spec import GradingSpec, load_spec

from . import provider_for

CLOSE = 0.10  # within 10% of the maximum counts as close


class DataError(ValueError):
    pass


def load_labels(folder: Path, spec: GradingSpec) -> tuple[dict[str, dict[str, float]], dict[str, list[SubmissionFile]]]:
    """(instructor scores by submission and criterion, files by submission). Raises DataError on anything off."""
    folder = Path(folder)
    try:
        rows = list(csv.DictReader((folder / "labels.csv").read_text(encoding="utf-8").splitlines()))
    except FileNotFoundError:
        raise DataError(f"{folder}/labels.csv not found") from None
    ids = {c.id: c for c in spec.criteria}
    scores: dict[str, dict[str, float]] = defaultdict(dict)
    for n, row in enumerate(rows, start=2):
        try:
            sub, cid, value = row["submission"].strip(), row["criterion_id"].strip(), float(row["instructor_score"])
        except (KeyError, TypeError, ValueError, AttributeError):
            raise DataError(f"labels.csv line {n}: need submission, criterion_id and a numeric instructor_score") from None
        if cid not in ids:
            raise DataError(f"labels.csv line {n}: {cid!r} is not a criterion of {spec.assignment_id}")
        if not 0 <= value <= ids[cid].max_points:
            raise DataError(f"labels.csv line {n}: {value} is outside 0-{ids[cid].max_points:g} for {cid}")
        scores[sub][cid] = value
    files: dict[str, list[SubmissionFile]] = {}
    for sub, given in scores.items():
        missing = set(ids) - set(given)
        if missing:
            raise DataError(f"{sub}: no instructor score for {', '.join(sorted(missing))}")
        directory = folder / "submissions" / sub
        found = sorted(p for p in directory.rglob("*") if p.is_file()) if directory.is_dir() else []
        if not found:
            raise DataError(f"no files in {directory}")
        files[sub] = [SubmissionFile(filename=p.name, content=p.read_text(encoding="utf-8", errors="replace")) for p in found]
    if not scores:
        raise DataError("labels.csv has no rows")
    return dict(scores), files


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3 or len(set(xs)) < 2 or len(set(ys)) < 2:
        return None
    return round(statistics.correlation(xs, ys), 3)


def compare(spec: GradingSpec, instructor: dict[str, dict[str, float]], grader: dict[str, dict[str, float]]) -> dict:
    """The numbers, from two score tables. Submissions the grader could not grade are listed, not counted."""
    maximum = {c.id: c.max_points for c in spec.criteria}
    total_max = sum(maximum.values())
    both = [s for s in instructor if s in grader]
    out: dict = {"submissions": len(instructor), "graded": len(both), "ungraded": sorted(set(instructor) - set(both))}
    if not both:
        return out
    inst_total = [sum(instructor[s].values()) for s in both]
    gr_total = [sum(grader[s].values()) for s in both]
    diffs = [g - i for g, i in zip(gr_total, inst_total)]
    out["total"] = {
        "max_points": total_max,
        "mean_abs_error": round(statistics.fmean(abs(d) for d in diffs), 2),
        "mean_bias": round(statistics.fmean(diffs), 2),
        "within_10pct": round(sum(abs(d) <= CLOSE * total_max for d in diffs) / len(diffs), 2),
        "correlation": _pearson(inst_total, gr_total),
    }
    out["criteria"] = {}
    for cid, top in maximum.items():
        d = [grader[s][cid] - instructor[s][cid] for s in both]
        out["criteria"][cid] = {
            "max_points": top,
            "mean_abs_error": round(statistics.fmean(abs(x) for x in d), 2),
            "mean_bias": round(statistics.fmean(d), 2),
            "within_10pct": round(sum(abs(x) <= CLOSE * top for x in d) / len(d), 2),
        }
    ranked = sorted(zip(both, inst_total, gr_total), key=lambda t: -abs(t[2] - t[1]))
    out["largest_disagreements"] = [
        {"submission": s, "instructor": round(i, 2), "grader": round(g, 2), "difference": round(g - i, 2)} for s, i, g in ranked[:5]
    ]
    return out


async def grade_all(provider, spec: GradingSpec, files: dict[str, list[SubmissionFile]], runs: int = 1) -> dict[str, dict[str, float]]:
    table: dict[str, dict[str, float]] = {}
    for sub, items in files.items():
        outcomes = [o for o in [await grade_submission(spec, items, provider) for _ in range(runs)] if o.succeeded]
        if outcomes:
            table[sub] = {c.id: statistics.fmean(next(x.score for x in o.criteria if x.id == c.id) for o in outcomes) for c in spec.criteria}
    return table


async def evaluate(provider, folder: Path, assignment: str, runs: int = 1) -> dict:
    spec = load_spec(assignment)
    instructor, files = load_labels(Path(folder), spec)
    report = compare(spec, instructor, await grade_all(provider, spec, files, runs))
    report.update({"model": getattr(provider, "model_id", "?"), "assignment": assignment, "runs_per_submission": runs})
    return report


def render(report: dict) -> str:
    if "total" not in report:
        return f"No submission could be graded ({report['submissions']} tried)."
    t = report["total"]
    corr = "n/a" if t["correlation"] is None else f"{t['correlation']:+.2f}"
    lines = [
        f"{report['model']} on {report['assignment']}: {report['graded']} of {report['submissions']} submissions graded, {report['runs_per_submission']} run(s) each",
        f"total (out of {t['max_points']:g}): mean error {t['mean_abs_error']} points, bias {t['mean_bias']:+} (positive = grader more generous), "
        f"within 10% on {t['within_10pct']:.0%}, correlation {corr}",
        f"{'criterion':<18}{'max':>5}{'error':>7}{'bias':>7}{'close':>7}",
    ]
    for cid, c in report["criteria"].items():
        lines.append(f"{cid:<18}{c['max_points']:>5g}{c['mean_abs_error']:>7}{c['mean_bias']:>+7}{c['within_10pct']:>7.0%}")
    lines.append("largest disagreements: " + "; ".join(f"{d['submission']} (instructor {d['instructor']}, grader {d['grader']})" for d in report["largest_disagreements"]))
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data", required=True, help="folder with labels.csv and submissions/")
    parser.add_argument("--assignment", required=True, help="assignment id whose spec the instructor graded against")
    parser.add_argument("--model", required=True)
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--out")
    args = parser.parse_args()
    try:
        report = asyncio.run(evaluate(provider_for(args.model), Path(args.data), args.assignment, args.runs))
    except DataError as exc:
        raise SystemExit(f"Problem with the label data: {exc}")
    print(render(report))
    if args.out:
        with open(args.out, "w") as f:
            json.dump(report, f, indent=2)


if __name__ == "__main__":
    main()
