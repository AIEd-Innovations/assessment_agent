from dataclasses import asdict
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel

from assessment_agent import config, config_file
from assessment_agent.agents.orchestrator import assess_submission
from assessment_agent.auth import Instructor, require_instructor
from assessment_agent.database import agent_repo, database, owner_repo, storable, submissions_repo
from assessment_agent.llm import LLMAuthError, SUPPORTED_MODELS
from assessment_agent.api.model_header import selected_model_header
from assessment_agent.llm.models import ModelMismatchError
from assessment_agent.models import AssessmentRequest, AssessmentResult, RegradeRequest, ResultStatus, ReviewRequest, SubmissionFile
from assessment_agent.spec import SpecNotFoundError

router = APIRouter(tags=["assessment"], dependencies=[Depends(require_instructor)])
ApiKey = Header(None, alias="X-LLM-API-Key")
# The model chosen with that key. Grading uses the assignment's model; this only guards the key.
SelectedModel = Depends(selected_model_header)


async def _read_text_upload(upload: UploadFile) -> str:
    try:
        return (await upload.read()).decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(400, f"{upload.filename} is not a UTF-8 text file")


async def _grade(body: AssessmentRequest, repo, api_key: str | None, instructions: str = "",
                 template: str | None = None, temperature: float | None = None,
                 selected_model: str | None = None) -> AssessmentResult:
    try:
        return await assess_submission(body, repo, api_key, instructions, template, temperature, selected_model)
    except ModelMismatchError as exc:
        raise HTTPException(409, str(exc))
    except SpecNotFoundError as exc:
        raise HTTPException(404, str(exc))
    except LLMAuthError as exc:
        raise HTTPException(401, str(exc))


async def _assess(request: Request, course_id: str, body: AssessmentRequest, api_key: str | None, instructor: Instructor | None,
                  selected_model: str | None = None) -> AssessmentResult:
    if not body.files:
        raise HTTPException(400, "At least one file is required")
    if sum(len(f.content) for f in body.files) > config.MAX_UPLOAD_CHARS:
        raise HTTPException(400, f"Submission exceeds {config.MAX_UPLOAD_CHARS} characters")
    owner_repo(request, course_id, instructor)
    temperature, template = config_file.in_force(database(request), course_id)
    result = await _grade(body, agent_repo(request, course_id), api_key, template=template, temperature=temperature,
                          selected_model=selected_model)
    return agent_repo(request, course_id).insert_result(storable(result.model_dump()), submitted_files=[file.model_dump() for file in body.files])


@router.post("/submit", response_model=AssessmentResult)
async def submit_assessment(request: Request, course_id: str = Form(...), student_id: str = Form(...), assignment_id: str = Form(...), files: list[UploadFile] = File(...), api_key: str | None = ApiKey, selected_model: str | None = SelectedModel, instructor: Instructor | None = Depends(require_instructor)):
    submission = [SubmissionFile(filename=f.filename or f"file{i + 1}", content=await _read_text_upload(f)) for i, f in enumerate(files)]
    return await _assess(request, course_id, AssessmentRequest(student_id=student_id, assignment_id=assignment_id, files=submission), api_key, instructor, selected_model)


@router.post("/submit-json", response_model=AssessmentResult)
async def submit_assessment_json(request: Request, course_id: str, body: AssessmentRequest, api_key: str | None = ApiKey, selected_model: str | None = SelectedModel, instructor: Instructor | None = Depends(require_instructor)):
    return await _assess(request, course_id, body, api_key, instructor, selected_model)


@router.get("/models")
async def list_models(request: Request, course_id: str, instructor: Instructor | None = Depends(require_instructor)):
    owner_repo(request, course_id, instructor)
    return {"default": config.DEFAULT_MODEL, "models": [asdict(m) for m in SUPPORTED_MODELS.values()]}


@router.get("/results")
async def list_results(request: Request, course_id: str, instructor: Instructor | None = Depends(require_instructor), student_id: str | None = None, assignment_id: str | None = None, status: Optional[ResultStatus] = None, latest: bool = False):
    repo, _ = owner_repo(request, course_id, instructor)
    return repo.list_results(student_id=student_id, assignment_id=assignment_id, status=status, latest=latest)


@router.get("/results/{submission_id}")
async def get_result(request: Request, submission_id: str, course_id: str, instructor: Instructor | None = Depends(require_instructor)):
    result = owner_repo(request, course_id, instructor)[0].get_result(submission_id)
    if result is None:
        raise HTTPException(404, f"Submission '{submission_id}' not found")
    return result


@router.post("/results/{submission_id}/regrade", response_model=AssessmentResult)
async def regrade_result(request: Request, submission_id: str, course_id: str, regrade: RegradeRequest | None = None, api_key: str | None = ApiKey, selected_model: str | None = SelectedModel, instructor: Instructor | None = Depends(require_instructor)):
    repo, _ = owner_repo(request, course_id, instructor)
    original = repo.get_result(submission_id)
    if original is None:
        raise HTTPException(404, f"Submission '{submission_id}' not found")
    files = repo.get_submitted_files(submission_id)
    if files is None:
        raise HTTPException(409, "The submitted files were not stored for this result; resubmit to grade it again")
    instructions = regrade.instructions.strip() if regrade else ""
    body = AssessmentRequest(student_id=original["student_id"], assignment_id=original["assignment_id"], files=[SubmissionFile(**file) for file in files])
    temperature, template = config_file.in_force(database(request), course_id)
    result = await _grade(body, agent_repo(request, course_id), api_key, instructions, template, temperature, selected_model)
    if result.score is None:
        raise HTTPException(502, "Regrading failed, so no new result was saved; the previous grade is unchanged")
    result.regrade_of, result.regrade_instructions = submission_id, instructions
    return agent_repo(request, course_id).insert_result(storable(result.model_dump()), submitted_files=files)


@router.post("/results/{submission_id}/review")
async def review_result(request: Request, submission_id: str, course_id: str, review: ReviewRequest, instructor: Instructor | None = Depends(require_instructor)):
    repo, actor_id = owner_repo(request, course_id, instructor)
    try:
        result = repo.review_result(submission_id, final_score=review.final_score, notes=review.notes, reviewed_by=actor_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if result is None:
        raise HTTPException(404, f"Submission '{submission_id}' not found")
    return result


@router.get("/results/{submission_id}/provenance")
async def get_provenance(request: Request, submission_id: str, course_id: str, instructor: Instructor | None = Depends(require_instructor)):
    provenance = owner_repo(request, course_id, instructor)[0].get_provenance(submission_id)
    if provenance is None:
        raise HTTPException(404, f"No provenance record for submission '{submission_id}'")
    return provenance


# ── Student submissions waiting to be graded ──────────────────────────────────
#
# Students hand work in to the shared `student_submissions` collection (ui-student).
# The instructor presses Grade Submissions; it is graded with their key and saved as a
# result that points back at the submission, which is never changed.

#: Grading is one model call per student, so a class is graded a few at a time to stay
#: within a serverless request.
MAX_BATCH = 10


@router.get("/submissions")
async def list_submissions(request: Request, course_id: str, assignment_id: str | None = None, graded: bool | None = None, instructor: Instructor | None = Depends(require_instructor)):
    """Each student's newest attempt per assignment, marked graded or not. Filenames only."""
    owner_repo(request, course_id, instructor)
    return submissions_repo(request, course_id, instructor).list_submissions(assignment_id=assignment_id, graded=graded, latest=True)


@router.post("/grade-pending")
async def grade_pending(request: Request, course_id: str, assignment_id: str, limit: int = Query(3, ge=1, le=MAX_BATCH), skip: list[str] = Query(default=[]), api_key: str | None = ApiKey, selected_model: str | None = SelectedModel, instructor: Instructor | None = Depends(require_instructor)):
    """Grade up to `limit` students whose newest attempt has no grade yet.

    Returns what was graded, what could not be, and how many are still waiting. Call again
    until `remaining` is 0, passing the failed ids as `skip`.
    """
    owner_repo(request, course_id, instructor)
    # Without a key the offline mock grades. For a signed-in instructor that would fill the
    # queue with invented grades, so it is refused.
    if instructor is not None and not api_key:
        raise HTTPException(400, "Add your API key before grading submissions")
    subs = submissions_repo(request, course_id, instructor)
    waiting = [row for row in subs.list_submissions(assignment_id=assignment_id, graded=False, latest=True)
               if row["submission_id"] not in skip]
    # Oldest first: whoever has waited longest.
    waiting.reverse()
    repo = agent_repo(request, course_id)
    temperature, template = config_file.in_force(database(request), course_id)
    results, failed = [], []
    for row in waiting[:limit]:
        submission = subs.get_submission(row["submission_id"])
        files = [SubmissionFile(**{"filename": f["filename"], "content": f["content"]}) for f in submission["files"]]
        if sum(len(f.content) for f in files) > config.MAX_UPLOAD_CHARS:
            failed.append({"submission_id": row["submission_id"], "student_id": row["student_id"], "error": f"Submission exceeds {config.MAX_UPLOAD_CHARS} characters"})
            continue
        body = AssessmentRequest(student_id=submission["student_id"], assignment_id=assignment_id, files=files)
        result = await _grade(body, repo, api_key, template=template, temperature=temperature, selected_model=selected_model)
        if result.score is None:
            # Nothing is saved, so the submission stays waiting rather than looking graded.
            failed.append({"submission_id": row["submission_id"], "student_id": row["student_id"], "error": " ".join(result.review_reasons) or "Grading failed"})
            continue
        document = storable(result.model_dump()) | {"student_submission_id": row["submission_id"]}
        results.append(repo.insert_result(document, submitted_files=[f.model_dump() for f in files]))
    return {"graded": results, "failed": failed, "remaining": max(len(waiting) - len(waiting[:limit]), 0)}


# ── The grading prompt, readable and editable ─────────────────────────────────

class SaveConfigFile(BaseModel):
    content: str


@router.get("/agent-config-file")
async def read_config_file(request: Request, course_id: str, instructor: Instructor | None = Depends(require_instructor)):
    owner_repo(request, course_id, instructor)
    return config_file.view(database(request), course_id)


@router.put("/agent-config-file")
async def save_config_file(request: Request, course_id: str, body: SaveConfigFile, instructor: Instructor | None = Depends(require_instructor)):
    _, actor_id = owner_repo(request, course_id, instructor)
    text = body.content.replace("\r\n", "\n")
    found = config_file.problems(text)
    if found:
        raise HTTPException(422, " ".join(found))
    config_file.save(database(request), course_id, text, actor_id)
    return config_file.view(database(request), course_id)


@router.delete("/agent-config-file")
async def reset_config_file(request: Request, course_id: str, instructor: Instructor | None = Depends(require_instructor)):
    owner_repo(request, course_id, instructor)
    config_file.reset(database(request), course_id)
    return config_file.view(database(request), course_id)
