"""Grades must satisfy the shared database's validator, which mongomock does not run."""
from datetime import datetime

from fastapi.testclient import TestClient

from run import app

COURSE = "test-course"


def test_provenance_timestamps_are_stored_as_dates():
    r = TestClient(app).post(
        "/submit", data={"course_id": COURSE, "student_id": "s1", "assignment_id": "hw1_sorting"},
        files={"files": ("sort.py", b"def sort(x): return sorted(x)", "text/plain")},
    )
    assert r.status_code == 200, r.text
    stored = app.state.database["assessment_results"].find_one()["provenance"]
    assert isinstance(stored["created_at"], datetime)
    assert stored["llm_calls"] and all(isinstance(c["timestamp"], datetime) for c in stored["llm_calls"])
    # and it still reads back as text through the API
    shown = TestClient(app).get(f"/results/{r.json()['submission_id']}/provenance", params={"course_id": COURSE}).json()
    assert isinstance(shown["created_at"], str)
