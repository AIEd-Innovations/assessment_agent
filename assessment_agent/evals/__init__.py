"""Evaluations for the grader: how it behaves, measured, not assumed.

Each module runs with a real model from the command line (`python -m assessment_agent.evals.<name> --help`),
reading the API key from the vendor's usual environment variable, and writes a JSON report. The same code runs
offline in the tests with scripted stand-in models, which checks the measuring, not the model.
"""
from __future__ import annotations

import os

from assessment_agent.llm import SUPPORTED_MODELS, get_llm_provider

KEY_ENV = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY"}


def provider_for(model: str, temperature: float | None = None):
    """A real provider for `model`, with the key from the environment. Exits with a clear message if it is not set."""
    if model not in SUPPORTED_MODELS:
        raise SystemExit(f"Unknown model {model!r}. Choose one of: {', '.join(SUPPORTED_MODELS)}")
    name = KEY_ENV[SUPPORTED_MODELS[model].vendor]
    key = os.environ.get(name)
    if not key:
        raise SystemExit(f"Set {name} to run {model}. The key is read from the environment and never written to a report.")
    return get_llm_provider(model, key, temperature)
