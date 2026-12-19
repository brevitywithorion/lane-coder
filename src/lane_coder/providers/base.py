"""Minimal LLMProvider protocol so any model backend can drive the agent loop."""

from __future__ import annotations

from typing import Protocol

from lane_coder.types import LLMResponse, Message, ToolSpec


class LLMProvider(Protocol):
    name: str
    model: str

    def complete(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        system_prompt: str,
    ) -> LLMResponse:
        ...
