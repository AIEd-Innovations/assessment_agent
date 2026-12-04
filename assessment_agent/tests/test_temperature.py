"""The temperature used for grading is a setting at the top of the grading file."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from assessment_agent import config_file
from assessment_agent.llm import get_llm_provider
from run import app

COURSE = {"course_id": "test-course"}


def with_temperature(value):
    return config_file.default_text().replace("temperature: default", f"temperature: {value}")


def test_by_default_none_is_sent_and_the_prompt_is_the_built_in_one():
    temperature, prompt = config_file.split(config_file.default_text())
    assert temperature is None
    assert prompt.startswith("You are grading") and "model settings" not in prompt


def test_a_chosen_number_is_read():
    assert config_file.split(with_temperature("0.2"))[0] == 0.2


def test_a_file_saved_before_the_setting_existed_is_all_prompt():
    _, prompt = config_file.split(config_file.default_text())
    assert config_file.split(prompt) == (None, prompt)
    assert config_file.problems(prompt) == []


@pytest.mark.parametrize("broken", [
    with_temperature("hot"), with_temperature("9"),
    config_file.default_text().replace("=== grading prompt ===\n", ""),
])
def test_a_bad_setting_cannot_be_saved(broken):
    r = TestClient(app).put("/agent-config-file", params=COURSE, json={"content": broken})
    assert r.status_code == 422


def test_saving_the_setting_reaches_the_grader():
    client = TestClient(app)
    assert client.put("/agent-config-file", params=COURSE, json={"content": with_temperature("0.4")}).status_code == 200
    temperature, prompt = config_file.in_force(app.state.database, COURSE["course_id"])
    assert temperature == 0.4 and prompt.startswith("You are grading")


@pytest.mark.parametrize("model", ["gpt-6-luna", "claude-haiku-5-5", "gemini-3.8-flash"])
def test_each_vendor_sends_a_temperature_only_when_set(model):
    assert get_llm_provider(model, "k", None)._extra == {}
    assert get_llm_provider(model, "k", 0.5)._extra == {"temperature": 0.5}
