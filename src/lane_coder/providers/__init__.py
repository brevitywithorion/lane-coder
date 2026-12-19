"""Factory for creating LLM provider adapters."""

from __future__ import annotations

from lane_coder.providers.anthropic_adapter import AnthropicProvider
from lane_coder.providers.base import LLMProvider
from lane_coder.providers.gemini_adapter import GeminiProvider
from lane_coder.providers.mock import MockProvider
from lane_coder.providers.openai_compat import OpenAICompatProvider

__all__ = [
    "AnthropicProvider",
    "GeminiProvider",
    "LLMProvider",
    "MockProvider",
    "OpenAICompatProvider",
    "create_provider",
]


def create_provider(
    name: str,
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
) -> LLMProvider:
    key = (name or "mock").strip().lower()
    if key == "mock":
        return MockProvider(model=model)
    if key in {"openai", "openai-compat", "xai", "ollama", "openrouter", "groq"}:
        return OpenAICompatProvider(model=model, api_key=api_key, base_url=base_url)
    if key == "anthropic":
        return AnthropicProvider(model=model, api_key=api_key, base_url=base_url)
    if key == "gemini":
        return GeminiProvider(model=model, api_key=api_key, base_url=base_url)
    raise ValueError(f"Unsupported provider '{name}'. Choose from: mock, openai, anthropic, gemini.")
