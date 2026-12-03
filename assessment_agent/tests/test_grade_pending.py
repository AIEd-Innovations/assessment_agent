"""Grading what students handed in to the database, and the editable grading prompt."""
from __future__ import annotations

import pytest
from aied_db import Role, guarded
from aied_db.repos import SubmissionRepo
from fastapi.testclient import TestClient

from assessment_agent import config_file
from run import app

TEST_COURSE_ID = "test-course"

ASSIGNMENT = "hw1_sorting"


@pytest.fixture
def client():
    return TestClient(app)


def hand_in(student, code="def sort(x): return sorted(x)"):
    repo = SubmissionRepo(guarded(app.state.database, Role.STUDENT, actor_id=student), TEST_COURSE_ID)
    return repo.submit(ASSIGNMENT, [{"filename": "sort.py", "content": code}])


def grade(client, **params):
    r = client.post("/grade-pending", params={"course_id": TEST_COURSE_ID, "assignment_id": ASSIGNMENT, **params})
    assert r.status_code == 200, r.text
    return r.json()


def test_pending_submissions_are_graded_and_linked(client):
    first, second = hand_in("alex"), hand_in("bella")
    out = grade(client)
    assert {r["student_id"] for r in out["graded"]} == {"alex", "bella"}
    assert out["remaining"] == 0 and out["failed"] == []
    stored = {r["student_submission_id"] for r in app.state.database["assessment_results"].find()}
    assert stored == {first["submission_id"], second["submission_id"]}


def test_the_students_work_is_not_changed(client):
    hand_in("alex")
    before = app.state.database["student_submissions"].find_one({}, {"_id": 0})
    grade(client)
    assert app.state.database["student_submissions"].find_one({}, {"_id": 0}) == before


def test_nothing_is_graded_twice_but_a_new_attempt_is(client):
    hand_in("alex")
    assert len(grade(client)["graded"]) == 1
    assert grade(client)["graded"] == []
    hand_in("alex", "def sort(x): return x")
    assert len(grade(client)["graded"]) == 1


def test_a_class_is_graded_in_batches(client):
    for student in ("a", "b", "c"):
        hand_in(student)
    first = grade(client, limit=2)
    assert (len(first["graded"]), first["remaining"]) == (2, 1)
    assert grade(client, limit=2)["remaining"] == 0


def test_the_queue_lists_who_is_waiting(client):
    hand_in("alex")
    url = {"course_id": TEST_COURSE_ID, "assignment_id": ASSIGNMENT, "graded": False}
    assert [r["student_id"] for r in client.get("/submissions", params=url).json()] == ["alex"]
    grade(client)
    assert client.get("/submissions", params=url).json() == []


def test_the_prompt_can_be_read_edited_and_reset(client):
    params = {"course_id": TEST_COURSE_ID}
    shown = client.get("/agent-config-file", params=params).json()
    assert shown["content"] == config_file.default_text() and not shown["customized"]
    edited = shown["content"].replace("You are grading", "You are carefully grading")
    saved = client.put("/agent-config-file", params=params, json={"content": edited}).json()
    assert saved["customized"] and "carefully grading" in saved["content"]
    assert config_file.template_for(app.state.database, TEST_COURSE_ID) == edited
    assert client.delete("/agent-config-file", params=params).json()["customized"] is False


@pytest.mark.parametrize("broken", [
    lambda t: t.replace("${criteria_block}", ""),
    lambda t: t.replace("${boundary}\n${submission_block}", "${submission_block}\n${boundary}"),
])
def test_a_prompt_that_loses_its_inputs_or_fence_is_refused(client, broken):
    r = client.put("/agent-config-file", params={"course_id": TEST_COURSE_ID}, json={"content": broken(config_file.default_text())})
    assert r.status_code == 422


def test_the_edited_prompt_is_what_grades(client):
    from assessment_agent.agents.grader import build_grading_prompt
    from assessment_agent.models import SubmissionFile
    from assessment_agent.spec import load_repo_spec_with_hash
    from aied_db.repos import AssessmentRepo

    spec, _ = load_repo_spec_with_hash(AssessmentRepo(app.state.database, TEST_COURSE_ID), ASSIGNMENT)
    edited = "MARKER ${title}\n" + config_file.default_text()
    prompt, _ = build_grading_prompt(spec, [SubmissionFile(filename="a.py", content="x")], "B", template=edited)
    assert prompt.startswith("MARKER ") and "${" not in prompt
