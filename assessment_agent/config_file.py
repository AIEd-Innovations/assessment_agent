"""
The grading prompt as one file the instructor can read, edit and reset, per course.

The built-in file is `prompts/grading.txt`. An edited copy lives in the shared
`agent_configs` collection (course scope, agent `assessment`, key `config_file`) and
replaces it for that course; resetting deletes the copy.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from uuid import uuid4

from assessment_agent.prompt_loader import PROMPTS_DIR

MAX_CHARS = 40_000
#: Words the prompt cannot lose: without them the grader would not receive that input.
REQUIRED = ("criteria_block", "submission_block", "boundary", "solution_block", "materials_block",
            "instructions_block", "preferences_block")
# The submission has to stay fenced, so that nothing a student writes reads as an instruction.
_FENCED = re.compile(r"^\$\{boundary\}[ \t]*\n\$\{submission_block\}[ \t]*\n\$\{boundary\}[ \t]*$", re.MULTILINE)


def default_text() -> str:
    with open(os.path.join(PROMPTS_DIR, "grading.txt"), encoding="utf-8") as fh:
        return fh.read()


def problems(text: str) -> list[str]:
    if len(text) > MAX_CHARS:
        return [f"The file is longer than {MAX_CHARS} characters."]
    found = [f"The file no longer uses ${{{word}}}." for word in REQUIRED if "${" + word + "}" not in text]
    if not found and not _FENCED.search(text):
        found.append("Keep ${submission_block} on its own line between two ${boundary} lines.")
    return found


def _query(course_id: str) -> dict:
    return {"scope": "course", "agent": "assessment", "key": "config_file", "course_id": course_id,
            "assignment_id": None, "user_id": None}


def saved(db, course_id: str) -> dict | None:
    return db["agent_configs"].find_one(_query(course_id))


def template_for(db, course_id: str) -> str | None:
    """The course's edited prompt, or None to use the built-in one."""
    document = saved(db, course_id)
    return document["value"] if document else None


def save(db, course_id: str, text: str, set_by: str) -> None:
    db["agent_configs"].update_one(
        _query(course_id),
        {"$set": {"value": text, "set_by": set_by, "updated_at": datetime.now(timezone.utc)},
         "$setOnInsert": {"config_id": str(uuid4())}},
        upsert=True,
    )


def reset(db, course_id: str) -> None:
    db["agent_configs"].delete_one(_query(course_id))


def view(db, course_id: str) -> dict:
    document = saved(db, course_id)
    updated = document["updated_at"] if document else None
    return {
        "agent": "assessment",
        "course_id": course_id,
        "content": document["value"] if document else default_text(),
        "default_content": default_text(),
        "customized": document is not None,
        "updated_by": document["set_by"] if document else None,
        "updated_at": updated.isoformat() if updated else None,
    }
