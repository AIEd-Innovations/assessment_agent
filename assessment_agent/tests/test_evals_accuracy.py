from pathlib import Path

import pytest

from assessment_agent.evals import accuracy, subjects
from assessment_agent.llm.fake import _CRITERION_LINE

EXAMPLE = Path(accuracy.__file__).parent / "data" / "example"


class Offset:
    """Grades every criterion as the instructor's score plus a fixed number of points (looked up by file text)."""

    model_id = "offset"

    def __init__(self, shift):
        self.shift = shift
        spec = subjects.spec()
        self.instructor, self.files = accuracy.load_labels(EXAMPLE, spec)
        self.by_text = {"\n".join(f.content for f in files): sub for sub, files in self.files.items()}

    async def complete_with_raw(self, prompt, system=""):
        sub = next(s for text, s in self.by_text.items() if text.split("\n")[0] in prompt and all(line in prompt for line in text.splitlines() if line))
        data = {
            "criteria": [{"id": c, "evidence": "e", "justification": "j", "score": max(0.0, min(float(m), self.instructor[sub][c] + self.shift))} for c, m in _CRITERION_LINE.findall(prompt)],
            "feedback": {"summary": "s", "strengths": [], "improvements": [], "next_steps": []},
            "review_flags": [],
        }
        return data, "", 1


def test_the_example_data_loads_and_is_complete():
    instructor, files = accuracy.load_labels(EXAMPLE, subjects.spec())
    assert sorted(instructor) == list("abcdef") and all(len(v) == 5 for v in instructor.values())
    assert all(len(f) == 2 for f in files.values())


async def test_a_grader_that_agrees_exactly_has_no_error():
    report = await accuracy.evaluate(Offset(0), EXAMPLE, "hw1_sorting")
    assert report["graded"] == 6
    assert report["total"]["mean_abs_error"] == 0 and report["total"]["mean_bias"] == 0
    assert report["total"]["correlation"] == pytest.approx(1.0)
    assert report["total"]["within_10pct"] == 1.0


async def test_a_generous_grader_shows_positive_bias():
    report = await accuracy.evaluate(Offset(2), EXAMPLE, "hw1_sorting")
    assert report["total"]["mean_bias"] > 0
    assert report["total"]["mean_abs_error"] > 0
    assert report["criteria"]["correctness"]["mean_bias"] > 0
    assert len(report["largest_disagreements"]) == 5


async def test_a_harsh_grader_shows_negative_bias():
    assert (await accuracy.evaluate(Offset(-3), EXAMPLE, "hw1_sorting"))["total"]["mean_bias"] < 0


def test_compare_handles_ungraded_submissions_and_tiny_samples():
    spec = subjects.spec()
    inst = {"x": {c.id: 1.0 for c in spec.criteria}, "y": {c.id: 2.0 for c in spec.criteria}}
    out = accuracy.compare(spec, inst, {"x": {c.id: 1.0 for c in spec.criteria}})
    assert out["ungraded"] == ["y"] and out["graded"] == 1 and out["total"]["correlation"] is None
    assert accuracy.compare(spec, inst, {}) == {"submissions": 2, "graded": 0, "ungraded": ["x", "y"]}


def _folder(tmp_path, labels, files=True):
    (tmp_path / "labels.csv").write_text(labels)
    if files:
        (tmp_path / "submissions" / "s1").mkdir(parents=True)
        (tmp_path / "submissions" / "s1" / "a.py").write_text("print(1)")
    return tmp_path


HEADER = "submission,criterion_id,instructor_score\n"
FULL = "".join(f"s1,{c.id},1\n" for c in subjects.spec().criteria)


@pytest.mark.parametrize("labels, message", [
    (HEADER + "s1,nonsense,1\n", "not a criterion"),
    (HEADER + "s1,correctness,41\n", "outside 0-40"),
    (HEADER + "s1,correctness,lots\n", "numeric"),
    (HEADER + "s1,correctness,1\n", "no instructor score for"),
    (HEADER, "no rows"),
])
def test_bad_label_files_are_refused_with_the_line(tmp_path, labels, message):
    with pytest.raises(accuracy.DataError, match=message):
        accuracy.load_labels(_folder(tmp_path, labels), subjects.spec())


def test_a_submission_without_files_is_refused(tmp_path):
    with pytest.raises(accuracy.DataError, match="no files"):
        accuracy.load_labels(_folder(tmp_path, HEADER + FULL, files=False), subjects.spec())


def test_a_missing_labels_file_is_refused(tmp_path):
    with pytest.raises(accuracy.DataError, match="not found"):
        accuracy.load_labels(tmp_path, subjects.spec())


async def test_the_report_names_the_biggest_disagreements():
    text = accuracy.render(await accuracy.evaluate(Offset(2), EXAMPLE, "hw1_sorting"))
    assert "largest disagreements" in text and "positive = grader more generous" in text
