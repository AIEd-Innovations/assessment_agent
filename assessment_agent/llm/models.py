"""The models an assignment can be graded with, and which vendor serves each one."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Vendor = Literal["anthropic", "openai", "gemini"]


@dataclass(frozen=True)
class Model:
    id: str
    vendor: Vendor
    name: str


SUPPORTED_MODELS: dict[str, Model] = {
    m.id: m
    for m in (
        Model("claude-opus-5-5", "anthropic", "Claude Opus 5.5"),
        Model("claude-sonnet-5-5", "anthropic", "Claude Sonnet 5.5"),
        Model("claude-haiku-5-5", "anthropic", "Claude Haiku 5.5"),
        Model("gpt-6-astra", "openai", "GPT-6 Astra"),
        Model("gpt-6.1-sol", "openai", "GPT-6.1 Sol"),
        Model("gpt-6-luna", "openai", "GPT-6 Luna"),
        # Removed: Google deprecated it on December 15. # Model("gemini-4-argon", "gemini", "Gemini 4 Argon"),
        Model("gemini-3.8-flash", "gemini", "Gemini 3.8 Flash"),
        Model("gemini-3.5-flash-lite", "gemini", "Gemini 3.5 Flash-Lite"),
    )
}


VENDOR_NAMES: dict[str, str] = {"anthropic": "Anthropic", "openai": "OpenAI", "gemini": "Google"}


def vendor_of_key(api_key: str) -> Vendor | None:
    """The vendor an API key plainly belongs to, from its prefix; None when that does not say."""
    if api_key.startswith("sk-ant-"):
        return "anthropic"
    if api_key.startswith("sk-"):
        return "openai"
    if api_key.startswith("AIza"):
        return "gemini"
    return None


class ModelMismatchError(Exception):
    """The teacher's key is for another vendor than the assignment's model. Nothing was sent."""


def check_key_vendor(model: str, api_key: str, selected_model: str | None = None) -> None:
    """Refuse to send a key to a vendor it does not belong to.

    `selected_model` is the model the teacher chose alongside the key; the key's prefix is
    checked as well, for clients that do not say.
    """
    wanted = SUPPORTED_MODELS[model]
    chosen = SUPPORTED_MODELS.get(selected_model or "")
    for vendor in (chosen.vendor if chosen else None, vendor_of_key(api_key)):
        if vendor and vendor != wanted.vendor:
            raise ModelMismatchError(
                f"This assignment is graded with {wanted.name} ({VENDOR_NAMES[wanted.vendor]}), but your key "
                f"is for {VENDOR_NAMES[vendor]}, so it was not sent. Send the lab to the Assessment Agent again "
                f"with your model selected, or use a key for {VENDOR_NAMES[wanted.vendor]}."
            )
