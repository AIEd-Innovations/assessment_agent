"""Where the student page hands in work.

The student app is a static page with small serverless functions. Its `api/submit` function checks the
student's sign-in and the lab key, then calls this endpoint with a shared secret (`STUDENT_SERVICE_TOKEN`), so the
database never has to be reachable from the browser. Anyone without the secret is refused, and with it unset
the endpoint is off.

The student is identified by the email the student app verified. It is the `student_id` on the submission, and
the instructor sees it in the Student Submissions tab. No `users` row is created, and no enrollment is needed:
holding the lab key is what gives a student access to the lab.
"""
from __future__ import annotations

import asyncio
import hmac
import math
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from aied_db import IntegrityError, Role, guarded
from aied_db.repos import SubmissionRepo

from assessment_agent import config
from assessment_agent.database import database
from assessment_agent.spec import SpecNotFoundError, check_id

router = APIRouter(prefix="/student", tags=["student"])

MAX_FILES = 5
_FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,99}")
_EMAIL = re.compile(r"[^@\s]{1,64}@[^@\s]{1,255}")


class StudentFile(BaseModel):
    filename: str = Field(max_length=100)
    content: str = Field(max_length=config.MAX_SUBMISSION_CHARS)


class StudentSubmit(BaseModel):
    course_id: str = Field(max_length=200)
    assignment_id: str = Field(max_length=200)
    student_email: str = Field(max_length=320)
    files: list[StudentFile]
    comment: str = Field("", max_length=2000)


def _when(value: str) -> datetime:
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def check_limits(history: list[dict], assignment_id: str, now: datetime | None = None) -> None:
    """Refuse (429) a student who has stored too much or is going too fast. `history` is their own rows in this course.

    The limits are in the database's view of the student's own submissions, so they hold however many server
    instances run, and one student's limit never touches another's."""
    now = now or datetime.now(timezone.utc)
    mine = [row for row in history if row["assignment_id"] == assignment_id]
    if len(mine) >= config.STUDENT_MAX_ATTEMPTS:
        raise HTTPException(429, f"You have used all {config.STUDENT_MAX_ATTEMPTS} attempts for this lab. Ask your instructor.")
    if mine and config.STUDENT_MIN_SECONDS_BETWEEN > 0:
        wait = config.STUDENT_MIN_SECONDS_BETWEEN - (now - max(_when(r["submitted_at"]) for r in mine)).total_seconds()
        if wait > 0:
            raise HTTPException(429, "Wait a few seconds before submitting again.", headers={"Retry-After": str(math.ceil(wait))})
    recent = [r for r in history if _when(r["submitted_at"]) > now - timedelta(hours=1)]
    if len(recent) >= config.STUDENT_MAX_PER_HOUR:
        raise HTTPException(429, "You have submitted a lot in the last hour. Try again later.", headers={"Retry-After": "600"})


@router.post("/submit", status_code=201)
async def submit(request: Request, body: StudentSubmit, x_service_token: str | None = Header(None)):
    """Store a student's submission. The Assessment Agent grades it later, when the instructor asks."""
    if not config.STUDENT_SERVICE_TOKEN:
        raise HTTPException(503, "Student submissions are not set up on this server")
    if not hmac.compare_digest((x_service_token or "").encode(), config.STUDENT_SERVICE_TOKEN.encode()):
        raise HTTPException(401, "Not allowed")

    email = body.student_email.strip().lower()
    if not _EMAIL.fullmatch(email):
        raise HTTPException(422, "student_email is not an email address")
    try:
        check_id(body.course_id)
        check_id(body.assignment_id)
    except SpecNotFoundError as exc:
        raise HTTPException(422, str(exc))
    if not body.files or len(body.files) > MAX_FILES:
        raise HTTPException(422, f"Send between 1 and {MAX_FILES} files")
    if any(not _FILENAME.fullmatch(f.filename) for f in body.files):
        raise HTTPException(422, "A file name uses letters, numbers and . _ - and spaces only")
    if sum(len(f.content) for f in body.files) > config.MAX_SUBMISSION_CHARS:
        raise HTTPException(413, "That submission is too long")
    if not any(f.content.strip() for f in body.files):
        raise HTTPException(422, "There is nothing to submit yet")

    # Confined to this student: the guard writes as them whatever the repo is asked.
    repo = SubmissionRepo(guarded(database(request), Role.STUDENT, actor_id=email), course_id=body.course_id)
    check_limits(await asyncio.to_thread(repo.list_submissions, student_id=email), body.assignment_id)
    for attempt in range(3):
        try:
            row = await asyncio.to_thread(
                repo.submit, body.assignment_id, [f.model_dump() for f in body.files],
                student_id=email, comment=body.comment,
            )
            break
        except IntegrityError:
            if attempt == 2:
                raise HTTPException(409, "Two submissions arrived at once. Try again.")
        except ValueError:
            raise HTTPException(404, "Your instructor has not sent this lab for grading yet.")
    return {"submission_id": row["submission_id"], "attempt": row["attempt"], "submitted_at": row["submitted_at"]}
