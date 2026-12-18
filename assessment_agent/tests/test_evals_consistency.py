import itertools

import pytest

from assessment_agent.evals import consistency
from assessment_agent.llm.fake import _CRITERION_LINE


class Scripted:
    """Scores the strong work from `strong` fractions in turn and the weak work at 20%."""

    model_id = "scripted"

    def __init__(self, strong):
        self.strong = itertools.cycle(strong)

    async def complete_with_raw(self, prompt, system=""):
        weak = "I did not get to the sorting part" in prompt
        fraction = 0.2 if weak else next(self.strong)
        data = {
            "criteria": [{"id": c, "evidence": "e", "justification": "j", "score": round(float(m) * fraction, 2)} for c, m in _CRITERION_LINE.findall(prompt)],
            "feedback": {"summary": "s", "strengths": [], "improvements": [], "next_steps": []},
            "review_flags": [],
        }
        return data, "x" * 400, 1000


async def test_a_steady_model_agrees_with_itself():
    report = await consistency.evaluate(Scripted([0.9]), runs=4)
    strong = report["submissions"]["strong"]
    assert strong["total"]["stdev"] == 0 and strong["agree_with_median"] == 1.0
    assert strong["total"]["mean"] == pytest.approx(90.0)
    assert report["submissions"]["weak"]["total"]["mean"] == pytest.approx(20.0)


async def test_a_model_that_wanders_is_measured_as_wandering():
    report = await consistency.evaluate(Scripted([0.5, 0.9, 0.7, 1.0]), runs=4)
    strong = report["submissions"]["strong"]
    assert strong["total"]["min"] == 50 and strong["total"]["max"] == 100
    assert strong["total"]["stdev"] > 10
    assert strong["agree_with_median"] < 1.0
    assert set(strong["criteria"]) == {"correctness", "input_output", "code_quality", "report_approach", "report_analysis"}


async def test_calls_time_and_cost_are_counted():
    report = await consistency.evaluate(Scripted([0.9]), runs=3, price=(3.0, 15.0))
    assert report["calls"] == 6 and report["mean_seconds_per_grade"] == 1.0
    assert report["est_tokens_in"] > 0 and report["est_tokens_out"] == 6 * 400 // 4
    expected = (report["est_tokens_in"] * 3.0 + report["est_tokens_out"] * 15.0) / 1_000_000
    assert report["est_cost_usd"] == pytest.approx(expected, abs=1e-4)


async def test_without_a_price_there_is_no_cost():
    assert (await consistency.evaluate(Scripted([0.9]), runs=1))["est_cost_usd"] is None


async def test_runs_that_fail_are_counted_not_averaged():
    class Broken:
        model_id = "broken"

        async def complete_with_raw(self, prompt, system=""):
            return {"nope": 1}, "", 1

    report = await consistency.evaluate(Broken(), runs=2)
    assert report["submissions"]["strong"] == {"graded_runs": 0, "failed_runs": 2}
    assert "every run failed" in consistency.render([report])


def test_prices_are_read_from_the_command_line_form():
    assert consistency._prices(["a=3,15", "b=0.5,2"]) == {"a": (3.0, 15.0), "b": (0.5, 2.0)}


async def test_the_table_has_a_row_per_model_and_submission():
    text = consistency.render([await consistency.evaluate(Scripted([0.9]), runs=2)])
    assert "strong" in text and "weak" in text and "estimates" in text
