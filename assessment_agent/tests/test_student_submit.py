"""The student app hands work in through /student/submit, and the instructor sees it."""
import mongomock
import pytest
from fastapi.testclient import TestClient

from assessment_agent import config
from assessment_agent.agents import orchestrator
from assessment_agent.llm.fake import FakeLLMProvider
from assessment_agent.auth import Instructor, require_instructor
from assessment_agent.main import create_assessment_app
from assessment_agent.tests.test_mongo_routes import COURSE_A, RUBRIC, seed_defaults

TOKEN = "service-secret-for-tests"
GOOD = {
    "course_id": COURSE_A, "assignment_id": "lab1", "student_email": "Sam@calpoly.edu",
    "files": [{"filename": "work.md", "content": "my linked list"}], "comment": "first try",
}


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setattr(config, "STUDENT_SERVICE_TOKEN", TOKEN)
    monkeypatch.setattr(config, "STUDENT_MIN_SECONDS_BETWEEN", 0)  # the limit tests set their own
    db = mongomock.MongoClient().aied
    seed_defaults(db)
    db["users"].insert_one({"id": "a", "sso_subject": "oid-a", "email": "a@calpoly.edu", "name": "A", "role": "instructor"})
    db["courses"].insert_one({"id": COURSE_A, "instructor_id": "a", "name": "A's course"})
    app = create_assessment_app()
    app.state.database = db
    app.dependency_overrides[require_instructor] = lambda: Instructor(email="a@calpoly.edu", name="A", oid="oid-a")
    with TestClient(app) as client:
        assert client.put("/assignments/lab1", params={"course_id": COURSE_A}, json=RUBRIC).status_code == 200
        yield client


def submit(client, body=GOOD, token=TOKEN):
    return client.post("/student/submit", json=body, headers={"X-Service-Token": token} if token is not None else {})


def test_a_submission_is_stored_and_the_instructor_can_list_and_grade_it(setup):
    resp = submit(setup)
    assert resp.status_code == 201
    assert resp.json()["attempt"] == 1
    listed = setup.get("/submissions", params={"course_id": COURSE_A, "assignment_id": "lab1"}).json()
    assert [s["student_id"] for s in listed] == ["sam@calpoly.edu"]  # the verified email, lower-cased
    assert submit(setup).json()["attempt"] == 2  # a resubmission is a new attempt, never an overwrite


def test_it_is_off_without_a_configured_secret(setup, monkeypatch):
    monkeypatch.setattr(config, "STUDENT_SERVICE_TOKEN", "")
    assert submit(setup).status_code == 503


@pytest.mark.parametrize("token", [None, "", "wrong", TOKEN + "x"])
def test_a_wrong_or_missing_secret_is_refused(setup, token):
    assert submit(setup, token=token).status_code == 401
    assert setup.get("/submissions", params={"course_id": COURSE_A, "assignment_id": "lab1"}).json() == []


def test_a_lab_that_was_not_sent_for_grading_says_so(setup):
    resp = submit(setup, {**GOOD, "assignment_id": "other-lab"})
    assert resp.status_code == 404
    assert "not sent this lab for grading" in resp.json()["detail"]


@pytest.mark.parametrize("change", [
    {"student_email": "not-an-email"},
    {"course_id": "../etc"},
    {"assignment_id": "a b"},
    {"files": []},
    {"files": [{"filename": "../x.md", "content": "hi"}]},
    {"files": [{"filename": "work.md", "content": "   "}]},
    {"files": [{"filename": f"f{i}.md", "content": "x"} for i in range(6)]},
])
def test_bad_submissions_are_422(setup, change):
    assert submit(setup, {**GOOD, **change}).status_code == 422


def test_an_over_long_submission_is_refused(setup, monkeypatch):
    monkeypatch.setattr(config, "MAX_SUBMISSION_CHARS", 20)
    files = [{"filename": "a.md", "content": "x" * 15}, {"filename": "b.md", "content": "y" * 15}]
    assert submit(setup, {**GOOD, "files": files}).status_code == 413


# ---- limits ---------------------------------------------------------------------

def test_a_student_cannot_exceed_the_attempts_for_one_lab(setup, monkeypatch):
    monkeypatch.setattr(config, "STUDENT_MAX_ATTEMPTS", 3)
    assert [submit(setup).status_code for _ in range(3)] == [201, 201, 201]
    refused = submit(setup)
    assert refused.status_code == 429 and "3 attempts" in refused.json()["detail"]
    # someone else is not affected
    other = {**GOOD, "student_email": "pat@calpoly.edu"}
    assert submit(setup, other).status_code == 201
    # the refused attempt was not stored: the next attempt number for Sam is still 4 once the limit is lifted
    monkeypatch.setattr(config, "STUDENT_MAX_ATTEMPTS", 10)
    assert submit(setup).json()["attempt"] == 4


def test_submitting_again_at_once_is_slowed_with_a_retry_after(setup, monkeypatch):
    monkeypatch.setattr(config, "STUDENT_MIN_SECONDS_BETWEEN", 30)
    assert submit(setup).status_code == 201
    again = submit(setup)
    assert again.status_code == 429
    assert 1 <= int(again.headers["Retry-After"]) <= 30
    assert submit(setup, {**GOOD, "student_email": "pat@calpoly.edu"}).status_code == 201


def test_a_student_who_floods_the_course_is_stopped_across_assignments(setup, monkeypatch):
    monkeypatch.setattr(config, "STUDENT_MAX_PER_HOUR", 2)
    from assessment_agent.tests.test_mongo_routes import RUBRIC

    for lab in ("lab2", "lab3"):
        assert setup.put(f"/assignments/{lab}", params={"course_id": COURSE_A}, json=RUBRIC).status_code == 200
    assert submit(setup).status_code == 201
    assert submit(setup, {**GOOD, "assignment_id": "lab2"}).status_code == 201
    flood = submit(setup, {**GOOD, "assignment_id": "lab3"})
    assert flood.status_code == 429 and flood.headers["Retry-After"]


def test_old_submissions_do_not_count_against_the_hourly_limit():
    from datetime import datetime, timedelta, timezone

    from assessment_agent.api.student_routes import check_limits

    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    old = [{"assignment_id": "lab1", "submitted_at": (now - timedelta(hours=2, minutes=i)).isoformat()} for i in range(80)]
    check_limits(old[:20], "lab9", now)  # 20 old rows: fine for another lab
    with pytest.raises(Exception) as info:
        check_limits(old, "lab1", now)   # but 80 attempts at one lab is over the per-lab cap
    assert info.value.status_code == 429


# ---- grades back to the student --------------------------------------------------

def results(client, email="sam@calpoly.edu", assignment="lab1", token=TOKEN):
    return client.post(
        "/student/results", json={"course_id": COURSE_A, "assignment_id": assignment, "student_email": email},
        headers={"X-Service-Token": token} if token is not None else {},
    )


class _RealLooking(FakeLLMProvider):
    model_id = "claude-sonnet-5-5"


def _grade_all(client, monkeypatch, real=False):
    """Grade what is waiting with the canned model; `real` makes the result look like a real model's."""
    monkeypatch.setattr(orchestrator, "get_llm_provider", lambda *a, **k: _RealLooking() if real else FakeLLMProvider())
    done = client.post("/grade-pending", params={"course_id": COURSE_A, "assignment_id": "lab1"},
                       headers={"X-LLM-API-Key": "AIza-test-key"})
    assert done.status_code == 200, done.text
    return done.json()


def _review(client, final_score=70, notes="Good start; see question 2."):
    listed = client.get("/results", params={"course_id": COURSE_A, "assignment_id": "lab1"}).json()
    rid = listed[0]["submission_id"]
    reviewed = client.post(f"/results/{rid}/review", params={"course_id": COURSE_A}, json={"final_score": final_score, "notes": notes})
    assert reviewed.status_code == 200, reviewed.text
    return rid


def test_results_need_the_secret_like_submit(setup):
    assert results(setup, token=None).status_code == 401
    assert results(setup, token="nope").status_code == 401


def test_before_grading_an_attempt_is_waiting(setup):
    submit(setup)
    got = results(setup).json()["attempts"]
    assert [(a["attempt"], a["state"]) for a in got] == [(1, "waiting")]
    assert "score" not in got[0]


def test_an_ai_grade_is_held_back_until_an_instructor_reviews_it(setup, monkeypatch):
    submit(setup)
    _grade_all(setup, monkeypatch)
    held = results(setup).json()["attempts"][0]
    assert held["state"] == "in_review" and "score" not in held and "feedback" not in held

    _review(setup, 70, "Good start; see question 2.")
    shown = results(setup).json()["attempts"][0]
    assert shown["state"] == "released" and shown["score"] == 70 and shown["reviewed_by_instructor"] is True
    assert shown["instructor_notes"] == "Good start; see question 2."
    assert shown["criteria"] and shown["feedback"]["summary"]


def test_the_student_never_gets_the_internals(setup, monkeypatch):
    submit(setup)
    _grade_all(setup, monkeypatch)
    _review(setup)
    text = results(setup).text
    for secret in ("provenance", "review_reasons", "evidence", "llm_calls", '"model"', "regrade", "latest_result_id"):
        assert secret not in text


def test_a_student_only_sees_their_own_attempts(setup):
    submit(setup)
    submit(setup, {**GOOD, "student_email": "pat@calpoly.edu"})
    assert [a["attempt"] for a in results(setup, "pat@calpoly.edu").json()["attempts"]] == [1]
    assert results(setup, "nobody@calpoly.edu").json() == {"attempts": []}


def test_with_the_setting_on_the_ai_grade_is_shown_before_review(setup, monkeypatch):
    monkeypatch.setattr(config, "STUDENT_SEES_AI_GRADES", True)
    submit(setup)
    _grade_all(setup, monkeypatch, real=True)
    shown = results(setup).json()["attempts"][0]
    assert shown["state"] == "released" and shown["reviewed_by_instructor"] is False and shown["score"] is not None


def test_what_is_releasable():
    from assessment_agent.api.student_routes import _releasable

    graded = {"score": 5.0, "status": "ai_graded", "mock": False}
    assert not _releasable(graded)                                            # held for review by default
    assert _releasable({**graded, "status": "instructor_graded"})             # reviewed: theirs to release
    assert not _releasable({**graded, "score": None, "status": "instructor_graded"})  # failed grading: nothing to show
    from assessment_agent import config as c

    old = c.STUDENT_SEES_AI_GRADES
    c.STUDENT_SEES_AI_GRADES = True
    try:
        assert _releasable(graded)
        assert not _releasable({**graded, "mock": True})                      # an offline mock grade is never shown unreviewed
    finally:
        c.STUDENT_SEES_AI_GRADES = old


def test_an_unreviewed_regrade_does_not_replace_the_reviewed_grade(setup, monkeypatch):
    submit(setup)
    _grade_all(setup, monkeypatch)
    rid = _review(setup, 40, "first")
    again = setup.post(f"/results/{rid}/regrade", params={"course_id": COURSE_A}, json={})
    assert again.status_code == 200, again.text
    # the student keeps the grade an instructor reviewed; an unreviewed regrade does not replace or hide it
    shown = results(setup).json()["attempts"][0]
    assert shown["state"] == "released" and shown["score"] == 40


@pytest.mark.parametrize("change", [{"student_email": "not-an-email"}, {"course_id": "../x"}, {"assignment_id": "a/b"}])
def test_bad_results_requests_are_422(setup, change):
    body = {"course_id": COURSE_A, "assignment_id": "lab1", "student_email": "sam@calpoly.edu", **change}
    assert setup.post("/student/results", json=body, headers={"X-Service-Token": TOKEN}).status_code == 422
