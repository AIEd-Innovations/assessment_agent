"""The student app hands work in through /student/submit, and the instructor sees it."""
import mongomock
import pytest
from fastapi.testclient import TestClient

from assessment_agent import config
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
