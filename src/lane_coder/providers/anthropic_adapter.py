"""Anthropic Messages API adapter."""

from __future__ import annotations

import json
import os
import urllib.request
from typing import Any

from lane_coder.types import LLMResponse, Message, ToolCall, ToolSpec


class AnthropicProvider:
    name = "anthropic"

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout_sec: int = 60,
    ) -> None:
        self.model = model or os.environ.get("ANTHROPIC_MODEL") or "claude-sonnet-4-20250514"
        self.api_key = api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY", "")
        self.base_url = (base_url or "https://api.anthropic.com/v1").rstrip("/")
        self.timeout_sec = timeout_sec

    def build_payload(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        system_prompt: str,
    ) -> dict[str, Any]:
        wire_messages: list[dict[str, Any]] = []
        for msg in messages:
            if msg.role == "assistant":
                blocks: list[dict[str, Any]] = []
                if msg.content:
                    blocks.append({"type": "text", "text": msg.content})
                for tc in msg.tool_calls:
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": tc.id,
                            "name": tc.name,
                            "input": tc.arguments,
                        }
                    )
                wire_messages.append({"role": "assistant", "content": blocks or msg.content})
            elif msg.role == "tool":
                wire_messages.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": msg.tool_call_id or "",
                                "content": msg.content,
                            }
                        ],
                    }
                )
            else:
                wire_messages.append({"role": "user", "content": msg.content})

        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 2048,
            "messages": wire_messages,
        }
        if system_prompt:
            payload["system"] = system_prompt
        if tools:
            payload["tools"] = [
                {
                    "name": t.name,
                    "description": t.description,
                    "input_schema": t.parameters,
                }
                for t in tools
            ]
        return payload

    def parse_response(self, data: dict[str, Any]) -> LLMResponse:
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        for block in data.get("content") or []:
            btype = block.get("type")
            if btype == "text":
                text_parts.append(str(block.get("text") or ""))
            elif btype == "tool_use":
                calls.append(
                    ToolCall(
                        id=str(block.get("id") or ""),
                        name=str(block.get("name") or ""),
                        arguments=dict(block.get("input") or {}),
                    )
                )
        usage_raw = data.get("usage") or {}
        usage = {k: int(v) for k, v in usage_raw.items() if isinstance(v, (int, float))}
        return LLMResponse(
            text="\n".join(text_parts).strip(),
            tool_calls=calls,
            model=str(data.get("model") or self.model),
            usage=usage,
        )

    def complete(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        system_prompt: str,
    ) -> LLMResponse:
        payload = self.build_payload(messages, tools, system_prompt)
        headers = {
            "Content-Type": "application/json",
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
        }
        req = urllib.request.Request(
            f"{self.base_url}/messages",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return self.parse_response(data)
