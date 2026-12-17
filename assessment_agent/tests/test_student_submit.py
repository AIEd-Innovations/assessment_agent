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
