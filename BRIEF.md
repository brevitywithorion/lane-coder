# Brief: Modular Coding Agent (working title: `lane-coder`)

## Problem and success picture
Hiring managers and startup founders hiring AI-native builders want proof that Orion can architect and ship real agent infrastructure from first principles, not just prompt wrappers. Based on Thorsten Ball's "How to Build an Agent" inner-loop pattern, this project is a clean, readable Python coding agent with two key upgrades:
1. Any LLM can power it (OpenAI-compatible, Anthropic, Gemini, local Ollama, plus an offline Mock provider for zero-cost tests and demos) AND any external LLM or client can invoke it over MCP.
2. Domain expertise lives in swappable, self-contained **lanes** (rules, code-structure reviewers, pipeline templates, and verification checks) rather than hardcoded prompts.

Success means a founder or engineer can clone the repo, run it offline in Mock mode or with their own API key, inspect a clean core loop (~300 to 500 lines), call it from an MCP client, and see how a specialized lane (starting with a generic Python lane plus a WoW Forever addon lane) enforces real structural and pipeline checks.

## Target job lanes
- Primary: Founders and CEOs hiring AI-native power users directly, plus AI Operations / Enablement / Implementation leads at small-to-mid companies.
- Proof value: Shows clean agent-loop architecture, provider abstraction, MCP interoperability, pluggable domain guardrails, and verifiable test harnesses.

## Appetite
Weekend MVP (1 to 2 days). Fixed time, variable scope.

## The one slice for v1
A clean Python package with:
1. **Core Agent Loop** (Amp-style): conversation state, tool dispatch, max-step guard, and structured run trace (`run.json`).
2. **Core Multipurpose Tools**: `read_file`, `list_files`, `edit_file` (safe search/replace or create), `search_files`, and a scoped `run_shell` (workspace-jailed, timeout-capped, read/build/test commands).
3. **Provider Adapters**: OpenAI-compatible (covers OpenAI, xAI, Groq, OpenRouter, Ollama), Anthropic, Gemini, and deterministic `mock` provider (runs free with no API key).
4. **MCP Server Interface**: exposes the coding agent (`run_task`, `review_project`, `list_lanes`, `inspect_lane`) over stdio MCP so Claude Desktop, Cursor, Grok Bot, or any MCP-capable LLM can call it directly.
5. **Pluggable Lane System** (`lanes/<lane_name>/`): each lane is one folder containing `lane.yaml`, `system_prompt.md`, `rules.md`, and an optional `checks.py` structural reviewer + pipeline validator.
   - **Lane 1: `general-python`** (default multipurpose lane: project layout check, `pytest`/syntax check, no secrets, clean diffs).
   - **Lane 2: `wow-forever-addon`** (real-world specialized plugin example: reviews WoW Forever addon structures and pipelines, checking dual `.toc` files `Name.toc` and `Name_Camelot.toc` with `Interface: 16001`, `Core.lua`/`UI.lua` layout, `ADDON_LOADED` type-checked `SavedVariables` init, `luac5.1` syntax checks, protected `#hwevent` API guardrails such as `C_AuctionHouse.PlaceBid`/`PostItem` and `:Click()` rules, and companion-script data file vs `SavedVariables` reload rules).

## Must / Should / Could
- **Must**:
  - Clean, modular Python 3.11+ codebase with a readable Amp-style inner loop.
  - CLI (`lane-coder run`, `lane-coder review`, `lane-coder lanes`, `lane-coder mcp`).
  - Provider adapters: `mock`, `openai` (any OpenAI-compatible base URL), `anthropic`, `gemini`.
  - Working MCP stdio server with at least 4 tools (`list_lanes`, `inspect_lane`, `review_project`, `run_task`).
  - Two complete lanes: `general-python` and `wow-forever-addon` (with real code-structure & pipeline review checks + sample fixture projects).
  - Workspace sandboxing (agent cannot read/edit outside target workspace root) and max-iteration/cost guardrails.
  - Automated test suite (`pytest`) covering loop, tools, sandbox boundaries, both lanes, and MCP server tool calls.
  - Clear README with architecture diagram, quickstart in Mock mode, how to call via MCP, and how to add a new lane in 10 minutes.
- **Should**:
  - Recorded canonical demo transcripts (one per lane) committed in `examples/` so readers see real runs immediately without spending tokens.
  - `wow-forever-addon` scaffold command or template (`Core.lua`, `UI.lua`, dual `.toc`, `Slash.lua`, companion data file pattern) plus a sample buggy addon fixture that the reviewer catches and the agent fixes.
- **Could**:
  - Streamable HTTP MCP transport alongside stdio.
  - Cost/token estimator per run in `run.json`.

## No-gos (won't build in v1)
- No web UI or `orionwills.com` demo page (public GitHub repo only per Orion's choice).
- No autonomous git push, deploy, or external network actions by the agent.
- No hardcoded API keys or real personal/guild data in fixtures or tests.
- No publishing or pushing to GitHub without Orion's explicit go-live OK.

## Rabbit holes and risks
- **Provider SDK bloat**: Keep provider adapters thin behind one small `LLMProvider` protocol (messages + tool schemas -> text + tool calls) so swapping models is trivial.
- **Shell tool safety**: `run_shell` must stay scoped to the target workspace directory, reject dangerous commands by default, and enforce strict timeouts.
- **WoW Forever rules drift**: Ground the `wow-forever-addon` lane strictly in verified WoW Forever 1.60.1 patterns (Interface `16001`, dual `.toc`, `luac5.1`, `#hwevent` rules, SavedVariables vs companion Lua data file) and make every rule inspectable in `rules.md`.

## Hosting and visibility
- Built and verified locally at `/workspace/modular-coding-agent`.
- Public GitHub repo (under Orion's chosen account/name) only after Orion reviews the finished repo, security audit passes, and Orion gives the OK to publish.

## Done checks (pass/fail)
1. Fresh install in a clean venv works from README commands alone, and `pytest` passes 100% with zero API keys (using `mock` provider).
2. `lane-coder review --lane wow-forever-addon <fixture>` catches 100% of planted structural/pipeline defects (missing `_Camelot.toc`, wrong Interface version, Lua 5.1 syntax error via `luac5.1`, unguarded protected `#hwevent` call, blind SavedVariables merge, writing to SavedVariables from a companion script) and passes cleanly on a valid fixture.
3. `lane-coder run --lane general-python --provider mock` and `lane-coder run --lane wow-forever-addon --provider mock` both execute the full inner loop (read -> review -> edit -> re-check), exit 0, and write a valid `run.json`.
4. Path-traversal and sandbox tests prove the agent refuses reads/edits outside the target workspace root.
5. MCP stdio server passes an automated client integration test calling `list_lanes`, `inspect_lane`, `review_project`, and `run_task`.
6. At least one live LLM provider smoke test (if Orion provides/approves a key run, capped under $1) or verified wire-format adapter tests for OpenAI-compatible, Anthropic, and Gemini.
7. Secret scan (`gitleaks` / regex check) reports 0 findings, and zero em dashes exist anywhere in the repo.
