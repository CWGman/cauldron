"""One-click Cloud provider connection presets for the Connections modal."""

from __future__ import annotations

from typing import Any

PROVIDER_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "groq",
        "name": "Groq (Free)",
        "label": "Groq (Free)",
        "base_url": "https://api.groq.com/openai/v1",
        "default_model": "openai/gpt-oss-120b",
    },
    {
        "id": "openrouter",
        "name": "OpenRouter (Free Router)",
        "label": "OpenRouter (Free Router)",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "openrouter/free",
    },
    {
        "id": "github-models",
        "name": "GitHub Models (Free)",
        "label": "GitHub Models (Free)",
        "base_url": "https://models.inference.ai.azure.com",
        "default_model": "gpt-4o",
    },
    {
        "id": "mistral",
        "name": "Mistral (Experiment)",
        "label": "Mistral (Experiment)",
        "base_url": "https://api.mistral.ai/v1",
        "default_model": "codestral-latest",
    },
    {
        "id": "gemini",
        "name": "Google AI Studio (Gemini)",
        "label": "Google AI Studio (Gemini)",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "default_model": "",
        "free_tier_only": True,
    },
    {
        "id": "custom",
        "name": "Custom OpenAI-Compatible",
        "label": "Custom OpenAI-Compatible",
        "base_url": "",
        "default_model": "",
    },
)
