from __future__ import annotations

import json

import pytest

from lane_coder.providers import create_provider
from lane_coder.providers.anthropic_adapter import AnthropicProvider
from lane_coder.providers.gemini_adapter import GeminiProvider
from lane_coder.providers.mock import MockProvider
from lane_coder.providers.openai_compat import OpenAICompatProvider
from lane_coder.types import Message, ToolCall, ToolSpec

TOOLS = [
    ToolSpec(
        name="read_file",
        description="Read a file.",
        parameters={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    )
]

HISTORY = [
    Message(role="user", content="Read app.py"),
    Message(
        role="assistant",
        content="Reading it.",
        tool_calls=[ToolCall(id="call_1", name="read_file", arguments={"path": "app.py"})],
    ),
    Message(role="tool", content="   1 | print('hi')", tool_call_id="call_1", tool_name="read_file"),
]


def test_openai_payload_wire_format():
    p = OpenAICompatProvider(model="test-model", api_key="unused", base_url="http://localhost:1/v1/")
    payload = p.build_payload(HISTORY, TOOLS, "SYSTEM")
    assert payload["model"] == "test-model"
    msgs = payload["messages"]
    assert msgs[0] == {"role": "system", "content": "SYSTEM"}
    assert msgs[1] == {"role": "user", "content": "Read app.py"}
    assert msgs[2]["role"] == "assistant"
    tc = msgs[2]["tool_calls"][0]
    assert tc["id"] == "call_1" and tc["type"] == "function"
    assert tc["function"]["name"] == "read_file"
    assert json.loads(tc["function"]["arguments"]) == {"path": "app.py"}
    assert msgs[3] == {"role": "tool", "tool_call_id": "call_1", "content": "   1 | print('hi')"}
    assert payload["tools"][0]["type"] == "function"
    assert payload["tools"][0]["function"]["parameters"]["required"] == ["path"]
    assert p.base_url == "http://localhost:1/v1"


def test_openai_parse_response():
    p = OpenAICompatProvider(model="fallback", api_key="unused")
    data = {
        "model": "gpt-test",
        "choices": [
            {
                "message": {
                    "content": None,
                    "tool_calls": [
                        {"id": "c9", "type": "function", "function": {"name": "read_file", "arguments": "{\"path\": \"a.py\"}"}}
                    ],
                }
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
    }
    data["choices"][0]["message"]["content"] = ""
    r = p.parse_response(data)
    assert r.model == "gpt-test"
    assert r.tool_calls[0].id == "c9"
    assert r.tool_calls[0].arguments == {"path": "a.py"}
    assert r.usage["total_tokens"] == 14
    text_only = p.parse_response({"choices": [{"message": {"content": "done"}}]})
    assert text_only.text == "done" and text_only.tool_calls == []


def test_anthropic_payload_wire_format():
    p = AnthropicProvider(model="claude-test", api_key="unused")
    payload = p.build_payload(HISTORY, TOOLS, "SYSTEM")
    assert payload["model"] == "claude-test"
    assert payload["system"] == "SYSTEM"
    assert payload["max_tokens"] > 0
    msgs = payload["messages"]
    assert msgs[0] == {"role": "user", "content": "Read app.py"}
    assert msgs[1]["role"] == "assistant"
    assert msgs[1]["content"][0] == {"type": "text", "text": "Reading it."}
    assert msgs[1]["content"][1] == {"type": "tool_use", "id": "call_1", "name": "read_file", "input": {"path": "app.py"}}
    assert msgs[2]["role"] == "user"
    assert msgs[2]["content"][0] == {"type": "tool_result", "tool_use_id": "call_1", "content": "   1 | print('hi')"}
    assert payload["tools"][0]["input_schema"]["required"] == ["path"]


def test_anthropic_parse_response():
    p = AnthropicProvider(model="claude-test", api_key="unused")
    r = p.parse_response(
        {
            "model": "claude-test",
            "content": [
                {"type": "text", "text": "Let me check."},
                {"type": "tool_use", "id": "toolu_1", "name": "read_file", "input": {"path": "b.py"}},
            ],
            "usage": {"input_tokens": 7, "output_tokens": 3},
        }
    )
    assert r.text == "Let me check."
    assert r.tool_calls[0].id == "toolu_1" and r.tool_calls[0].arguments == {"path": "b.py"}
    assert r.usage == {"input_tokens": 7, "output_tokens": 3}


def test_gemini_payload_wire_format():
    p = GeminiProvider(model="gemini-test", api_key="unused")
    payload = p.build_payload(HISTORY, TOOLS, "SYSTEM")
    assert payload["systemInstruction"] == {"parts": [{"text": "SYSTEM"}]}
    contents = payload["contents"]
    assert contents[0] == {"role": "user", "parts": [{"text": "Read app.py"}]}
    assert contents[1]["role"] == "model"
    assert contents[1]["parts"][1] == {"functionCall": {"name": "read_file", "args": {"path": "app.py"}}}
    assert contents[2]["role"] == "user"
    fr = contents[2]["parts"][0]["functionResponse"]
    assert fr["name"] == "read_file" and fr["response"] == {"result": "   1 | print('hi')"}
    decls = payload["tools"][0]["functionDeclarations"]
    assert decls[0]["name"] == "read_file"


def test_gemini_parse_response():
    p = GeminiProvider(model="gemini-test", api_key="unused")
    r = p.parse_response(
        {
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [
                            {"text": "Checking."},
                            {"functionCall": {"name": "read_file", "args": {"path": "c.py"}}},
                        ],
                    }
                }
            ],
            "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 2},
        }
    )
    assert r.text == "Checking."
    assert r.tool_calls[0].name == "read_file" and r.tool_calls[0].arguments == {"path": "c.py"}
    assert r.usage["promptTokenCount"] == 5


def test_mock_provider_first_step_lists_and_reviews():
    m = MockProvider()
    r = m.complete([Message(role="user", content="fix")], TOOLS + [ToolSpec("review_project", "", {})], "sys")
    assert [c.name for c in r.tool_calls] == ["list_files", "review_project"]


def test_mock_provider_stops_when_review_passes():
    m = MockProvider()
    history = [
        Message(role="user", content="fix"),
        Message(role="tool", content=json.dumps({"lane": "general-python", "passed": True, "findings": []}),
                tool_name="review_project", tool_call_id="mock_2"),
    ]
    r = m.complete(history, TOOLS, "sys")
    assert r.tool_calls == [] and "pass" in r.text


@pytest.mark.parametrize(
    "name,cls",
    [
        ("mock", MockProvider),
        ("openai", OpenAICompatProvider),
        ("ollama", OpenAICompatProvider),
        ("anthropic", AnthropicProvider),
        ("gemini", GeminiProvider),
    ],
)
def test_factory(name, cls):
    assert isinstance(create_provider(name), cls)


def test_factory_rejects_unknown():
    with pytest.raises(ValueError):
        create_provider("not-a-provider")
