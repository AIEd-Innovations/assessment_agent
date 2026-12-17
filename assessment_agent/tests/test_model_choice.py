"""The assignment's model and the teacher's key have to be the same vendor, or nothing is sent."""
from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from assessment_agent.llm.models import ModelMismatchError, check_key_vendor, vendor_of_key
from run import app

client = TestClient(app)


@pytest.mark.parametrize("key, vendor", [
    ("sk-ant-api03-x", "anthropic"), ("sk-proj-x", "openai"), ("sk-x", "openai"), ("AIzaX", "gemini"),
    ("something-else", None),
])
def test_vendor_is_read_from_the_key(key, vendor):
    assert vendor_of_key(key) == vendor


@pytest.mark.parametrize("model, key", [
    ("claude-sonnet-5-5", "sk-ant-x"), ("gpt-6.1-sol", "sk-proj-x"), ("gemini-3.8-flash", "AIzaX"),
    ("gemini-3.8-flash", "unfamiliar-format"),
])
def test_matching_or_unfamiliar_keys_pass(model, key):
    check_key_vendor(model, key)


@pytest.mark.parametrize("model, key, selected", [
    ("claude-sonnet-5-5", "sk-proj-x", None),
    ("gpt-6.1-sol", "sk-ant-x", None),
    ("gemini-3.8-flash", "sk-proj-x", None),
    ("claude-sonnet-5-5", "AIzaX", None),
    ("claude-sonnet-5-5", "unfamiliar-format", "gemini-3.8-flash"),
])
def test_another_vendors_key_is_refused(model, key, selected):
    with pytest.raises(ModelMismatchError, match="not sent"):
        check_key_vendor(model, key, selected)


def submit(headers):
    return client.post(
        "/submit",
        data={"student_id": "s1", "assignment_id": "hw1_sorting"},
        files=[("files", ("sort.py", b"def sort(x): return sorted(x)"))],
        headers=headers,
    )


@pytest.mark.parametrize("headers", [
    {"X-LLM-API-Key": "sk-proj-x"},
    {"X-LLM-API-Key": "unfamiliar-format", "X-LLM-Model": "gpt-6.1-sol"},
])
def test_mismatch_is_409_before_any_vendor_is_called(data_dir, headers):
    with patch("assessment_agent.agents.orchestrator.get_llm_provider") as factory:
        resp = submit(headers)
    assert resp.status_code == 409
    assert "Claude Sonnet 5.5 (Anthropic)" in resp.json()["detail"]
    assert headers["X-LLM-API-Key"] not in resp.text
    factory.assert_not_called()
    assert not (data_dir / "assessment_results.json").exists()


def test_same_vendor_model_picked_with_the_key_is_used(data_dir):
    """hw1_sorting is stored with a Claude model; picking another Claude model grades with that one."""
    with patch("assessment_agent.agents.orchestrator.get_llm_provider") as factory:
        factory.side_effect = RuntimeError("stop before any vendor call")
        try:
            submit({"X-LLM-API-Key": "sk-ant-x", "X-LLM-Model": "claude-haiku-5-5"})
        except RuntimeError:
            pass
    assert factory.call_args.args[0] == "claude-haiku-5-5"
