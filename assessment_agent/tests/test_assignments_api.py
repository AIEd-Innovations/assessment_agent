from unittest.mock import patch
from pathlib import Path

from fastapi.testclient import TestClient

from assessment_agent import config
from run import app

client = TestClient(app)

RUBRIC = {
    "title": "Lab 9: Stacks",
    "description": "Implement a stack.",
    "criteria": [
        {"id": "push_pop", "name": "Push and pop", "max_points": 60},
        {"id": "q1", "name": "Question 1", "max_points": 40, "expected_answer": "LIFO"},
    ],
    "guidance": "Partial credit is fine.",
    "model": "gemini-3.8-flash",
}


def create(assignment_id="lab9", body=RUBRIC):
    return client.put(f"/assignments/{assignment_id}", json=body)


def stored_assignment(assignment_id: str) -> dict:
    return app.state.database["assignments"].find_one({"course_id": "test-course", "assignment_id": assignment_id})


def stored_files(assignment_id: str, kind: str) -> list[dict]:
    return list(app.state.database["assignment_files"].find({"course_id": "test-course", "assignment_id": assignment_id, "kind": kind}))


def test_put_creates_an_assignment_without_leaking_expected_answers():
    resp = create()
    assert resp.status_code == 200
    assert resp.json()["source"] == "upload"
    assert resp.json()["max_score"] == 100
    rubric = client.get("/assignments/lab9/rubric").json()
    assert rubric["model"] == "gemini-3.8-flash"
    assert "LIFO" not in str(rubric)
    assert stored_assignment("lab9")["criteria"][1]["expected_answer"] == "LIFO"
    listed = {a["assignment_id"]: a for a in client.get("/assignments").json()}
    assert listed["lab9"]["source"] == "upload"


def test_invalid_rubrics_are_rejected():
    assert create(body={**RUBRIC, "criteria": []}).status_code == 400
    assert create(body={**RUBRIC, "model": "gpt-2"}).status_code == 400
    assert create("../etc", RUBRIC).status_code == 404


PREFERENCES = {
    "tone": "Encouraging",
    "feedback_detail": "Detailed",
    "partial_credit": "Strict",
    "notes": "Explain why each rubric criterion earned its score.",
}


def test_agent_config_defaults_and_persists_per_assignment():
    create()
    default = client.get("/assignments/lab9/agent-config")
    assert default.status_code == 200
    assert default.json() == {"tone": "Neutral", "feedback_detail": "Standard", "partial_credit": "Balanced", "notes": ""}

    saved = client.put("/assignments/lab9/agent-config", json=PREFERENCES)
    assert saved.status_code == 200
    assert saved.json() == PREFERENCES
    assert client.get("/assignments/lab9/agent-config").json() == PREFERENCES
    assert "agent_config" not in client.get("/assignments/lab9/rubric").json()


def test_agent_config_survives_a_rubric_replacement():
    create()
    client.put("/assignments/lab9/agent-config", json=PREFERENCES)
    create(body={**RUBRIC, "title": "Lab 9 v2"})
    assert client.get("/assignments/lab9/agent-config").json()["tone"] == "Encouraging"


def test_agent_config_for_a_built_in_example():
    assert client.put("/assignments/hw1_sorting/agent-config", json=PREFERENCES).status_code == 200
    assert stored_assignment("hw1_sorting")["source"] == "built-in"
    assert client.get("/assignments/hw1_sorting/agent-config").json()["partial_credit"] == "Strict"


def test_deleting_an_assignment_deletes_its_agent_config():
    create()
    client.put("/assignments/lab9/agent-config", json=PREFERENCES)
    assert client.delete("/assignments/lab9").status_code == 204
    create()
    assert client.get("/assignments/lab9/agent-config").json()["tone"] == "Neutral"


def test_invalid_agent_configs_are_rejected():
    create()
    assert client.put("/assignments/lab9/agent-config", json={"tone": "Sarcastic"}).status_code == 422
    assert client.put("/assignments/lab9/agent-config", json={"guardrail": "Never give a full answer"}).status_code == 422
    assert client.get("/assignments/nope/agent-config").status_code == 404
    assert client.put("/assignments/nope/agent-config", json=PREFERENCES).status_code == 404


def test_solution_is_stored_but_never_returned(make_pdf):
    assert client.put("/assignments/lab9/solution", files=[("files", ("s.py", b"x"))]).status_code == 404
    create()
    resp = client.put("/assignments/lab9/solution", files=[
        ("files", ("stack.py", b"class Stack: SOLUTION_MARKER = 1")),
        ("files", ("key.pdf", make_pdf("ANSWER KEY MARKER"))),
    ])
    assert resp.json()["files"] == ["stack.py", "key.pdf"]
    solution = {f["filename"]: f["extracted_text"] for f in stored_files("lab9", "solution")}
    assert "SOLUTION_MARKER" in solution["stack.py"]
    assert "ANSWER KEY MARKER" in solution["key.pdf"]
    for path in ("/assignments", "/assignments/lab9/rubric", "/assignments/lab9/materials"):
        assert "MARKER" not in client.get(path).text


def test_replacing_the_solution_removes_the_old_one():
    create()
    client.put("/assignments/lab9/solution", files=[("files", ("old.py", b"old"))])
    client.put("/assignments/lab9/solution", files=[("files", ("new.py", b"new"))])
    assert [f["filename"] for f in stored_files("lab9", "solution")] == ["new.py"]


def test_bad_solution_file_keeps_the_old_solution():
    create()
    client.put("/assignments/lab9/solution", files=[("files", ("old.py", b"old"))])
    resp = client.put("/assignments/lab9/solution", files=[("files", ("x.png", b"\x89PNG\xff\xfe"))])
    assert resp.status_code == 400
    assert [f["filename"] for f in stored_files("lab9", "solution")] == ["old.py"]


def test_materials_upload_list_and_delete(make_pdf, make_docx):
    create()
    resp = client.post("/assignments/lab9/materials", files=[
        ("files", ("notes.pdf", make_pdf("Stacks are LIFO"))),
        ("files", ("handout.docx", make_docx("Use push and pop"))),
        ("files", ("extra.md", b"# Extra")),
    ])
    assert resp.status_code == 200
    assert "warning" not in resp.json()
    names = [m["filename"] for m in client.get("/assignments/lab9/materials").json()]
    assert sorted(names) == ["extra.md", "handout.docx", "notes.pdf"]
    assert any("LIFO" in m["extracted_text"] for m in stored_files("lab9", "material"))

    assert client.delete("/assignments/lab9/materials/notes.pdf").status_code == 204
    assert sorted(m["filename"] for m in client.get("/assignments/lab9/materials").json()) == ["extra.md", "handout.docx"]
    assert client.delete("/assignments/lab9/materials/notes.pdf").status_code == 404


def test_materials_over_the_limit_warn(monkeypatch):
    monkeypatch.setattr(config, "MAX_MATERIAL_CHARS", 10)
    create()
    resp = client.post("/assignments/lab9/materials", files=[("files", ("long.txt", b"x" * 50))])
    assert "only the first 10" in resp.json()["warning"]


def test_unsupported_material_stores_nothing():
    create()
    resp = client.post("/assignments/lab9/materials", files=[
        ("files", ("ok.txt", b"fine")),
        ("files", ("x.png", b"\x89PNG\xff\xfe")),
    ])
    assert resp.status_code == 400
    assert client.get("/assignments/lab9/materials").json() == []


def test_uploaded_spec_replaces_a_fixture_assignment():
    assert stored_assignment("hw1_sorting")["source"] == "built-in"
    create("hw1_sorting")
    assert stored_assignment("hw1_sorting")["source"] == "upload"
    assert client.delete("/assignments/hw1_sorting").status_code == 204
    assert stored_assignment("hw1_sorting") is None


def test_fixture_and_unknown_assignments_can_be_deleted_or_return_404():
    assert client.delete("/assignments/hw1_sorting").status_code == 204
    assert client.delete("/assignments/nope").status_code == 404


def test_uploaded_assignment_is_graded():
    create()
    resp = client.post("/submit-json", json={
        "student_id": "s1", "assignment_id": "lab9", "files": [{"filename": "stack.py", "content": "class Stack: ..."}],
    })
    assert resp.status_code == 200
    assert resp.json()["max_score"] == 100


LAB = {
    "lab_id": "lab4",
    "title": "Linked Lists",
    "spec_markdown": "Implement a linked list.",
    "agent_instructions": "",
    "learning_objectives": ["pointers"],
    "difficulty": "basic",
    "approval_status": "approved",
    "version": 1,
    "material_content": "Lecture: nodes point to the next node.",
    "rubric": {"criteria": [{"name": "Correctness", "weight": 1, "description": "Works."}]},
    "quiz": [{"id": "q1", "question": "Search cost?", "type": "short_answer", "expected_answer": "O(n)", "rubric_points": 5}],
}


def import_lab(lab=LAB, path="/assignments/import/lab4", headers=None):
    async def fake_fetch(lab_id, course_id, authorization):
        return lab
    with patch("assessment_agent.curriculum.fetch_lab", fake_fetch):
        return client.post(path, headers=headers)


def test_import_creates_the_lab_and_its_quiz(data_dir: Path):
    resp = import_lab()
    assert resp.status_code == 200
    assert resp.json() == {"imported": ["lab4", "lab4-quiz"], "material": True}
    assert stored_assignment("lab4")["source"] == "curriculum-designer lab4 v1"
    assert stored_assignment("lab4-quiz")["criteria"][0]["expected_answer"] == "O(n)"
    assert "nodes point" in stored_files("lab4", "material")[0]["extracted_text"]
    assert "O(n)" not in client.get("/assignments/lab4-quiz/rubric").text


def test_reimport_keeps_the_uploaded_solution():
    import_lab()
    client.put("/assignments/lab4/solution", files=[("files", ("list.py", b"class Node: ..."))])
    import_lab({**LAB, "version": 2})
    assert stored_assignment("lab4")["source"] == "curriculum-designer lab4 v2"
    assert [f["filename"] for f in stored_files("lab4", "solution")] == ["list.py"]


def test_import_grades_with_the_chosen_model_and_a_reimport_without_one_keeps_it():
    import_lab(headers={"X-LLM-Model": "gpt-6.1-sol"})
    assert {stored_assignment(i)["model"] for i in ("lab4", "lab4-quiz")} == {"gpt-6.1-sol"}
    import_lab()
    assert stored_assignment("lab4")["model"] == "gpt-6.1-sol"
    import_lab(headers={"X-LLM-Model": "gemini-3.8-flash"})
    assert stored_assignment("lab4")["model"] == "gemini-3.8-flash"


def test_import_with_an_unknown_model_changes_nothing():
    assert import_lab(headers={"X-LLM-Model": "no-such-model"}).status_code == 400
    assert stored_assignment("lab4") is None


def test_import_into_a_chosen_assignment_id():
    assert import_lab(path="/assignments/import/lab4?assignment_id=hw4").json()["imported"] == ["hw4", "hw4-quiz"]


def test_unapproved_lab_is_409():
    assert import_lab({**LAB, "approval_status": "pending"}).status_code == 409
