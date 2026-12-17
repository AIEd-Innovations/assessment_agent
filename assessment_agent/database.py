"""MongoDB and course-ownership dependencies for the Assessment Agent."""
from __future__ import annotations

from fastapi import HTTPException, Request

from aied_db import Role, guarded
from aied_db.repos import AssessmentRepo, SubmissionRepo
from aied_db._util import to_dt
from aied_db.stores import MongoSystemStore

from assessment_agent import config
from assessment_agent.auth import Instructor


def database(request: Request):
    """The process-wide database set during application startup."""
    return request.app.state.database


def owner_repo(request: Request, course_id: str, instructor: Instructor | None) -> tuple[AssessmentRepo, str]:
    """Return an instructor-scoped repo after verifying course ownership.

    Local development has no configured Microsoft app and therefore receives an
    anonymous development actor. Production always has an Instructor here.
    """
    db = database(request)
    actor_id = "local_instructor"
    if instructor is not None:
        system = MongoSystemStore(guarded(db, Role.INSTRUCTOR, actor_id=instructor.oid))
        user = system.get_user_by_sso_subject(instructor.oid)
        course = system.get_course(course_id)
        if user is None or course is None or course.get("instructor_id") != user["id"]:
            raise HTTPException(403, "You do not own this course")
        if config.ENFORCE_ROLES and user.get("role") not in ("instructor", "admin"):
            raise HTTPException(403, "This tool is for instructors. Ask an administrator to give your account instructor access.")
        actor_id = user["id"]
    return AssessmentRepo(guarded(db, Role.INSTRUCTOR, actor_id=actor_id), course_id), actor_id


def agent_repo(request: Request, course_id: str) -> AssessmentRepo:
    """The insert-only Assessment Agent view used to persist grading output."""
    return AssessmentRepo(guarded(database(request), Role.ASSESSMENT_AGENT, actor_id="assessment_agent"), course_id)


def submissions_repo(request: Request, course_id: str, instructor: Instructor | None) -> SubmissionRepo:
    """Read-only view of what students handed in. Call `owner_repo` first."""
    actor_id = instructor.oid if instructor else "local_instructor"
    return SubmissionRepo(guarded(database(request), Role.INSTRUCTOR, actor_id=actor_id), course_id)


def storable(result: dict) -> dict:
    """A graded result as the shared database accepts it.

    The models carry timestamps as ISO strings; the database's validator requires dates
    inside `provenance`, which `insert_result` stores as given. Without this every grade
    is rejected by a real MongoDB (mongomock does not run validators).
    """
    provenance = result.get("provenance")
    if not provenance:
        return result
    return result | {"provenance": provenance | {
        "created_at": to_dt(provenance.get("created_at")),
        "llm_calls": [call | {"timestamp": to_dt(call.get("timestamp"))} for call in provenance.get("llm_calls") or []],
    }}
