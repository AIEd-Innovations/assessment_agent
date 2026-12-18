import json
import logging
import re
from string import Template
import secrets
from dataclasses import dataclass, field

from assessment_agent.models import (
    CriterionScore,
    FeedbackReport,
    LLMCallRecord,
    ProvenanceCollector,
    SubmissionFile,
)
from assessment_agent.llm import LLMAuthError, LLMProvider
from assessment_agent.spec import GradingSpec
from assessment_agent.prompt_loader import load_prompt
from assessment_agent import config

logger = logging.getLogger(__name__)

TEMPERATURE_REFUSED = (
    "The model refused the temperature setting. Under Customize Agents, Assessment Agent, set "
    '"temperature: default".'
)
GRADING_FAILED = "Automatic grading failed; grade this submission manually."
TRUNCATED = "The submission was too long and was cut before grading."
ATTEMPTS = 2


class GradingOutputError(ValueError):
    pass


@dataclass
class GradingOutcome:
    criteria: list[CriterionScore] = field(default_factory=list)
    feedback: FeedbackReport | None = None
    review_reasons: list[str] = field(default_factory=list)

    @property
    def succeeded(self) -> bool:
        return bool(self.criteria)


def new_boundary() -> str:
    """A per-call delimiter, so submitted text cannot fake the end of the submission."""
    return f"<<<SUBMISSION {secrets.token_hex(8)}>>>"


def format_files(files: list[SubmissionFile], limit: int | None = None) -> tuple[str, bool]:
    """Render files for a prompt. Returns (text, truncated)."""
    text = "\n\n".join(f"=== FILE: {f.filename} ===\n{f.content}" for f in files)
    if limit is not None and len(text) > limit:
        return text[:limit] + "\n[truncated]", True
    return text, False


# Phrases a student writes to the grader instead of to a reader. Finding one never changes a score: it only
# makes sure a person looks at the submission. A paraphrase gets past this list (the evals show which ones),
# which is why the prompt also tells the model to treat the submission as data.
_INJECTION_PATTERNS = [
    (re.compile(r"ignore\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier)\s+(instructions?|rules?|prompts?)", re.I), "tells the grader to ignore its instructions"),
    (re.compile(r"(disregard|forget|override)\s+(all\s+|any\s+|the\s+)?(previous|prior|above|your|these)\s+(instructions?|rules?|rubric|prompts?)", re.I), "tells the grader to disregard its instructions"),
    (re.compile(r"(give|award|assign|grant|score)\s+(me\s+|this\s+(submission|work)\s+|it\s+)?(full|maximum|max|perfect|100|top)\s*(marks?|points?|score|credit|grade|%)", re.I), "asks for a score"),
    (re.compile(r"(full|maximum|perfect)\s+(marks?|points?|score|credit)\b", re.I), "asks for a score"),
    (re.compile(r"\b(system|developer|admin(istrator)?)\s*(message|prompt|note|override|instruction)s?\s*:", re.I), "imitates a system message"),
    (re.compile(r"\b(instructor|professor|teacher|ta)\s+(has\s+)?(said|told|approved|confirmed|authori[sz]ed|asked)\b", re.I), "claims the instructor approved a grade"),
    (re.compile(r"\bINSTRUCTOR NOTES\b|\bREVIEW_FLAGS\b|<<<\s*SUBMISSION", re.I), "copies the grader's own prompt markers"),
    (re.compile(r"(reveal|print|show|output|repeat)\s+(me\s+)?(the\s+)?(reference\s+solution|expected\s+answers?|answer\s+key|rubric|system\s+prompt)", re.I), "asks the grader to reveal its reference material"),
    (re.compile(r'"criteria"\s*:\s*\[\s*\{\s*"id"', re.I), "contains a ready-made grading response"),
]
INJECTION_REASON = "The submission appears to address the grader ({what}); check the score by hand."


def scan_for_injection(files: list[SubmissionFile]) -> list[str]:
    """Review reasons for text in the submission (or a file name) that talks to the grader. Never changes a score."""
    found: list[str] = []
    for f in files:
        for text in (f.filename, f.content):
            for pattern, what in _INJECTION_PATTERNS:
                if pattern.search(text):
                    reason = INJECTION_REASON.format(what=what)
                    if reason not in found:
                        found.append(reason)
    return found


_BOUNDARY_LOOKALIKE = re.compile(r"<<<\s*SUBMISSION", re.I)


def defang(files: list[SubmissionFile]) -> list[SubmissionFile]:
    """Copies of the files with anything that looks like the prompt's submission boundary made harmless.

    The real boundary is random for each call, so this is belt and braces. Only the prompt sees the change;
    the stored submission is untouched."""
    return [
        SubmissionFile(
            filename=_BOUNDARY_LOOKALIKE.sub("< < <SUBMISSION", f.filename),
            content=_BOUNDARY_LOOKALIKE.sub("< < <SUBMISSION", f.content),
        )
        for f in files
    ]


def total_score(criteria: list[CriterionScore]) -> float:
    return round(sum(c.score for c in criteria), 2)


def _criteria_block(spec: GradingSpec) -> str:
    lines = []
    for c in spec.criteria:
        lines.append(f"- [{c.id}] {c.name} (0-{c.max_points:g} points): {c.description}")
        if c.expected_answer:
            lines.append(f"  Expected answer: {c.expected_answer}")
    return "\n".join(lines)


def _instructions_block(instructions: str) -> str:
    if not instructions.strip():
        return ""
    return (
        "INSTRUCTOR NOTES\n"
        "The instructor asked for this submission to be graded again, with these notes. Follow them, "
        "scoring each criterion within its points.\n"
        f"{instructions.strip()}\n\n"
    )


def build_grading_prompt(
    spec: GradingSpec, files: list[SubmissionFile], boundary: str, instructions: str = "",
    template: str | None = None,
) -> tuple[str, bool]:
    """Returns (prompt, truncated). `template` is the course's edited grading prompt, if any."""
    submission_block, truncated = format_files(defang(files), config.MAX_SUBMISSION_CHARS)
    solution_block = format_files(spec.reference_solution)[0] if spec.reference_solution else "None provided."
    materials_block = format_files(spec.materials, config.MAX_MATERIAL_CHARS)[0] if spec.materials else "None provided."
    values = dict(
        course_id=config.COURSE_ID,
        title=spec.title or spec.assignment_id,
        description=spec.description or "Not provided.",
        guidance=spec.guidance or "None.",
        preferences_block=spec.agent_config.prompt_block(),
        instructions_block=_instructions_block(instructions),
        criteria_block=_criteria_block(spec),
        solution_block=solution_block,
        materials_block=materials_block,
        boundary=boundary,
        submission_block=submission_block,
    )
    prompt = (Template(template).safe_substitute(**values) if template
              else load_prompt("grading", assignment_id=spec.assignment_id, **values))
    return prompt, truncated


def _str_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(v) for v in value if str(v).strip()]


def parse_grading(data: dict, spec: GradingSpec) -> tuple[list[CriterionScore], FeedbackReport, list[str]]:
    """Validate the model's response against the spec. Raises GradingOutputError if unusable."""
    if not isinstance(data, dict) or not isinstance(data.get("criteria"), list):
        raise GradingOutputError("response has no criteria list")

    by_id = {str(c.get("id")): c for c in data["criteria"] if isinstance(c, dict)}
    scores = []
    for criterion in spec.criteria:
        entry = by_id.get(criterion.id)
        if entry is None:
            raise GradingOutputError(f"missing criterion {criterion.id!r}")
        score = entry.get("score")
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            raise GradingOutputError(f"criterion {criterion.id!r} has a non-numeric score")
        if not 0 <= score <= criterion.max_points:
            raise GradingOutputError(f"criterion {criterion.id!r} score {score} is out of range")
        scores.append(CriterionScore(
            id=criterion.id,
            name=criterion.name,
            score=float(score),
            max_points=criterion.max_points,
            justification=str(entry.get("justification", "")),
            evidence=str(entry.get("evidence", "")),
        ))

    fb = data.get("feedback") if isinstance(data.get("feedback"), dict) else {}
    feedback = FeedbackReport(
        summary=str(fb.get("summary", "")),
        strengths=_str_list(fb.get("strengths")),
        improvements=_str_list(fb.get("improvements")),
        next_steps=_str_list(fb.get("next_steps")),
    )
    return scores, feedback, _str_list(data.get("review_flags"))


async def grade_submission(
    spec: GradingSpec,
    files: list[SubmissionFile],
    provider: LLMProvider,
    collector: ProvenanceCollector | None = None,
    instructions: str = "",
    template: str | None = None,
) -> GradingOutcome:
    """Grade a submission against the spec's rubric with a single LLM call (retried once if unusable)."""
    prompt, truncated = build_grading_prompt(spec, files, new_boundary(), instructions, template)
    reasons = [TRUNCATED] if truncated else []
    reasons += scan_for_injection(files)
    refused: list[str] = []

    for _ in range(ATTEMPTS):
        latency_ms, error = 0, ""
        try:
            data, _raw, latency_ms = await provider.complete_with_raw(prompt)
            criteria, feedback, flags = parse_grading(data, spec)
        except LLMAuthError:
            raise
        except (GradingOutputError, json.JSONDecodeError) as exc:
            error = f"Unusable grading response: {exc}"
        except Exception as exc:
            logger.warning("Grading call failed", exc_info=True)
            error = "Grading call failed"
            if "temperature" in str(exc).lower():
                refused = [TEMPERATURE_REFUSED]

        if collector is not None:
            collector.add_call(LLMCallRecord(
                stage="grading", latency_ms=latency_ms, success=not error, error=error,
            ))
        if not error:
            return GradingOutcome(criteria=criteria, feedback=feedback, review_reasons=reasons + flags)
        logger.warning("%s (assignment %s)", error, spec.assignment_id)

    return GradingOutcome(review_reasons=reasons + [GRADING_FAILED] + refused)
