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


# ---- A model name the teacher typed, sent with X-LLM-Vendor ----

from assessment_agent.llm.models import resolve_model, storable_model


def test_a_typed_model_resolves_with_its_vendor():
    model = resolve_model("openai:gpt-7-new")
    assert (model.id, model.vendor) == ("gpt-7-new", "openai")
    assert resolve_model("claude-haiku-5-5").vendor == "anthropic"
    assert resolve_model("nobody:gpt-7-new") is None
    assert resolve_model("openai:bad name!") is None
    assert resolve_model(None) is None


def test_an_assignment_keeps_a_supported_model_of_the_typed_vendor():
    assert storable_model("openai:gpt-7-new") == "gpt-6-astra"
    assert storable_model("gemini:gemini-9") == "gemini-3.8-flash"
    assert storable_model("claude-haiku-5-5") == "claude-haiku-5-5"
    assert storable_model(None) is None


def test_typed_model_is_used_when_it_is_the_same_vendor(data_dir):
    with patch("assessment_agent.agents.orchestrator.get_llm_provider") as factory:
        factory.side_effect = RuntimeError("stop before any vendor call")
        try:
            submit({"X-LLM-API-Key": "sk-ant-x", "X-LLM-Model": "claude-sonnet-9", "X-LLM-Vendor": "anthropic"})
        except RuntimeError:
            pass
    assert factory.call_args.args[0] == "claude-sonnet-9"
    assert factory.call_args.kwargs["vendor"] == "anthropic"


def test_typed_model_of_another_vendor_is_refused_before_any_vendor_is_called(data_dir):
    with patch("assessment_agent.agents.orchestrator.get_llm_provider") as factory:
        resp = submit({"X-LLM-API-Key": "unfamiliar-format", "X-LLM-Model": "gpt-7-new", "X-LLM-Vendor": "openai"})
    assert resp.status_code == 409
    assert "unfamiliar-format" not in resp.text
    factory.assert_not_called()


@pytest.mark.parametrize("headers, message", [
    ({"X-LLM-Model": "gpt-7-new"}, "Send X-LLM-Vendor"),
    ({"X-LLM-Model": "gpt-7-new", "X-LLM-Vendor": "mistral"}, "Unsupported vendor"),
    ({"X-LLM-Model": "bad name!", "X-LLM-Vendor": "openai"}, "letters, numbers"),
    ({"X-LLM-Model": "claude-haiku-5-5", "X-LLM-Vendor": "openai"}, "is a Anthropic model"),
])
def test_bad_model_headers_are_400(data_dir, headers, message):
    resp = submit({"X-LLM-API-Key": "sk-x", **headers})
    assert resp.status_code == 400
    assert message in resp.json()["detail"]
