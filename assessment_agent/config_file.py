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
SETTINGS_HEADING = "=== model settings ==="
PROMPT_HEADING = "=== grading prompt ==="
_SETTINGS = f"""{SETTINGS_HEADING}
# temperature: how much the grading varies between runs. "default" sends none, so the model
# uses its own; or give a number from 0 to 2 (lower is steadier). Some models refuse numbers.
temperature: default
{PROMPT_HEADING}
"""

# The submission has to stay fenced, so that nothing a student writes reads as an instruction.
_FENCED = re.compile(r"^\$\{boundary\}[ \t]*\n\$\{submission_block\}[ \t]*\n\$\{boundary\}[ \t]*$", re.MULTILINE)


def default_text() -> str:
    with open(os.path.join(PROMPTS_DIR, "grading.txt"), encoding="utf-8") as fh:
        return _SETTINGS + fh.read()


def split(text: str) -> tuple[float | None, str]:
    """(temperature to send or None, grading prompt). A file without the settings part,
    such as one saved before it existed, is all prompt. Raises ValueError for a bad setting."""
    if not text.lstrip().startswith(SETTINGS_HEADING):
        return None, text
    settings, found, prompt = text.lstrip()[len(SETTINGS_HEADING):].partition(PROMPT_HEADING + "\n")
    if not found:
        raise ValueError(f'Keep the "{PROMPT_HEADING}" line after the model settings.')
    temperature = None
    for line in settings.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, _, raw = line.partition(":")
        raw = raw.strip().lower()
        if name.strip().lower() != "temperature":
            raise ValueError(f'Unknown model setting "{name.strip()}". The only one is "temperature".')
        if raw in ("default", "auto"):
            temperature = None
            continue
        try:
            temperature = float(raw)
        except ValueError:
            temperature = -1.0
        if not 0 <= temperature <= 2:
            raise ValueError('temperature must be "default" or a number from 0 to 2.')
    return temperature, prompt


def problems(text: str) -> list[str]:
    if len(text) > MAX_CHARS:
        return [f"The file is longer than {MAX_CHARS} characters."]
    try:
        _, text = split(text)
    except ValueError as exc:
        return [str(exc)]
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
    """The course's edited file, or None to use the built-in one."""
    document = saved(db, course_id)
    return document["value"] if document else None


def in_force(db, course_id: str) -> tuple[float | None, str | None]:
    """(temperature, edited prompt) for this course's grading; (None, None) when unedited."""
    text = template_for(db, course_id)
    return split(text) if text else (None, None)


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
