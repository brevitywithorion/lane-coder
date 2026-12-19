# lane-coder

A small, readable coding agent that **any LLM can power** and that **any LLM can call**.

lane-coder follows the inner-loop pattern from Thorsten Ball's [How to Build an Agent](https://ampcode.com/notes/how-to-build-an-agent): the model gets a task and a handful of tools, the loop runs the tools, feeds the results back, and repeats until the model is done. Two things are added on top:

1. **Swappable LLM backends.** OpenAI-compatible APIs (OpenAI, xAI, Groq, OpenRouter, Ollama), Anthropic, Gemini, and a deterministic offline `mock` provider that needs no API key.
2. **Pluggable lanes.** Domain knowledge lives in self-contained lane folders (`lanes/<name>/`) with a system prompt, rules, and an optional structural reviewer, instead of being hardcoded into the agent.

It also ships a stdio **MCP server**, so Claude Desktop, Cursor, or any MCP-capable client can list lanes, review projects, and run tasks.

## Architecture

```mermaid
flowchart LR
    CLI[lane-coder CLI] --> Agent
    MCP[MCP client<br/>Claude Desktop, Cursor, ...] -- stdio JSON-RPC --> Server[mcp_server.py] --> Agent
    subgraph Core
        Agent[CodingAgent<br/>inner loop] --> Tools[ToolRegistry<br/>list_files, read_file, edit_file,<br/>search_files, run_shell, review_project]
        Tools --> Sandbox[WorkspaceSandbox<br/>blocks ../, absolute, symlink escapes]
        Agent --> Provider[LLMProvider]
    end
    Provider --> Mock[mock]
    Provider --> OAI[openai-compatible]
    Provider --> ANT[anthropic]
    Provider --> GEM[gemini]
    Agent -- loads --> Lane[LaneSpec]
    LaneDir["lanes/name/<br/>lane.yaml, system_prompt.md,<br/>rules.md, checks.py"] --> Lane
    Agent -- writes --> Trace[run.json]
```

The loop in plain words:

1. Build the system prompt from core instructions plus the lane's `system_prompt.md` and `rules.md`.
2. Ask the provider for the next response.
3. If it returns tool calls, run each one through the sandboxed `ToolRegistry` and append the results.
4. Repeat until the model answers without tool calls, or `max_steps` is reached.
5. Record every step in a `RunTrace` and optionally write `run.json`.

## Project layout

```
src/lane_coder/
  agent.py            inner loop, system prompt, run trace
  tools.py            sandboxed tools + lane review_project tool
  sandbox.py          workspace path jail
  cli.py              lanes | inspect | review | run | mcp | serve
  mcp_server.py       stdio JSON-RPC MCP server
  server.py           web checker, HTTP review API, remote HTTP MCP
  providers/          mock, openai_compat, anthropic_adapter, gemini_adapter
  lanes/              lane discovery and loading
lanes/
  general-python/     default multipurpose lane (PY001 to PY003)
  wow-forever-addon/  specialized plugin example (hard rules WOW001 to WOW011, advisory WOWP warnings)
                        each lane may add mock_fixes.py for deterministic mock-mode demo repairs
fixtures/             buggy and valid sample projects for both lanes
examples/             canonical mock-mode run traces
tests/                pytest suite (offline)
```

## Quickstart (mock mode, no API key)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

pytest -q

lane-coder lanes
lane-coder inspect --lane general-python

# Review only (exit 0 = pass, exit 1 = findings)
lane-coder review --lane general-python fixtures/python-valid
lane-coder review --lane wow-forever-addon fixtures/wow-addon-buggy

# Full agent loop on copies, so the fixtures stay untouched
cp -r fixtures/python-buggy /tmp/demo-python
lane-coder run --lane general-python --workspace /tmp/demo-python \
  --task "Review the project and fix every lane finding." \
  --provider mock --trace-out run.json

cp -r fixtures/wow-addon-buggy /tmp/demo-addon
lane-coder run --lane wow-forever-addon --workspace /tmp/demo-addon \
  --task "Review the addon and fix every lane finding." \
  --provider mock --trace-out run.json
```

Each mock run follows the same path: `list_files -> review_project -> read_file -> edit_file -> review_project`, then a final answer. See `examples/run-general-python.json` and `examples/run-wow-forever-addon.json` for recorded traces.

Note: the `mock` provider is a deterministic stand-in for demos and tests. It asks the active lane's optional `mock_fixes.py` how to repair the planted defects in the bundled fixtures, so the core stays domain-neutral. Real models plan their own fixes from the lane rules.

## Live LLM providers

Copy `.env.example` to `.env` and export the variables you need (lane-coder reads them from the environment).

| Provider flag | Environment variables | Notes |
| --- | --- | --- |
| `--provider openai` | `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_MODEL` | Any OpenAI-compatible endpoint. Point `OPENAI_BASE_URL` at xAI, Groq, OpenRouter, or local Ollama (`http://localhost:11434/v1`). |
| `--provider anthropic` | `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` | Anthropic Messages API. |
| `--provider gemini` | `GEMINI_API_KEY`, `GEMINI_MODEL` | Google Gemini generateContent API. |

```bash
lane-coder run --lane general-python --workspace ./my-project \
  --task "Add type hints to calculator/ops.py and keep tests passing." \
  --provider openai --model gpt-4o-mini --max-steps 12 --trace-out run.json
```

Use `--base-url` to override the endpoint for one run.

## Call it over MCP

Start the server with `lane-coder mcp`. It speaks newline-delimited JSON-RPC 2.0 over stdio and exposes four tools:

| Tool | What it does |
| --- | --- |
| `list_lanes` | Lists available lane packs. |
| `inspect_lane` | Returns a lane's metadata, system prompt, and rules. |
| `review_project` | Runs a lane's structural and pipeline reviewer on a workspace. |
| `run_task` | Runs the agent loop on a workspace with a chosen lane and provider (default `mock`). |

Example client config (Claude Desktop style):

```json
{
  "mcpServers": {
    "lane-coder": {
      "command": "/absolute/path/to/.venv/bin/lane-coder",
      "args": ["mcp"]
    }
  }
}
```

## Lanes

### general-python (default)

| Rule | Check |
| --- | --- |
| PY001 | Every `.py` file parses (`ast.parse`). |
| PY002 | No hardcoded secrets (`sk-`, `AIza`, `ghp_`, AWS, Slack token shapes). |
| PY003 | `pytest` passes when the project has tests; skipped cleanly when it has none. |

### wow-forever-addon (plugin example)

A specialized lane showing how a domain pack plugs in. It reviews World of Warcraft Forever 1.60.1 addon structure and companion-script pipelines.

Hard rules (errors, any one fails the review):

| Rule | Check |
| --- | --- |
| WOW001 | Manifest validity: plain, `_Camelot`, `_Forever`, and `_Mainline` `.toc` names are valid; library manifests are ignored; at least one top-level manifest loads on Forever (plain, `_Camelot`, `_Forever`, or `_Mainline`); load conditions, `\` separators, and `..\` paths are handled; plain and `_Camelot` / `_Forever` file lists must agree. |
| WOW002 | Forever-targeted manifests include `16001` or `16002`, alone or in a comma-separated list. |
| WOW003 | Every `.lua` file compiles with `luac5.1`; files are read safely even when not UTF-8. |
| WOW004 | No unprotected `#hwevent` auction calls, no scripted `:Click()` on Blizzard frames, no taint-prone Blizzard panel calls. |
| WOW005 | Declared `SavedVariables` are initialized on `ADDON_LOADED` with `type(...)` checks; `DB = DB or {}` and `= nil` resets are accepted. |
| WOW006 | Companion scripts never write to `WTF/.../SavedVariables` (read-only access is fine). |
| WOW007 | Secret-capable values (chat args, auras, `UnitHealth` / `UnitPower`, `GetRaidTargetIndex`, tooltip data) are guarded with `issecretvalue` / `canaccessvalue` / `IsSecret` helpers. |
| WOW008 | No bare calls to removed Classic globals (`GetItemInfo`, `GetSpellInfo`, `UnitAura`, `IsAddOnLoaded`, ...); `C_` forms are fine. |
| WOW009 | No `COMBAT_LOG_EVENT_UNFILTERED` or `CombatLogGetCurrentEventInfo(`; use `C_DamageMeter` or `UNIT_COMBAT`. |
| WOW010 | No flavor detection traps (`WOW_PROJECT_ID == WOW_PROJECT_MAINLINE` alone, `interface >= 100000`, "starts with 1"). |
| WOW011 | No `local name, realm = UnitName(` and no table keyed by `GetRealmName()` without a fallback. |

Loose / advisory policy (warnings, never fail a review), inspired by [EllesmereUI CONTRIBUTING.md](https://github.com/EllesmereGaming/EllesmereUI/blob/main/.github/CONTRIBUTING.md):

| Rule | Advice |
| --- | --- |
| WOWP001 | Lua 5.1 only: no `goto` or `::labels::`. |
| WOWP002 | ASCII only punctuation: no em or en dashes, no curly quotes (locale files skipped). |
| WOWP003 | Prefer events over `OnUpdate` polling. |
| WOWP004 | Register non-lifecycle events via `pcall` or `C_EventUtils.IsEventValid`. |
| WOWP005 | Prefer `TooltipDataProcessor` over Classic `OnTooltipSetItem` hooks. |
| WOWP006 | Stay well under Lua 5.1's 200 locals per function. |
| WOWP008 | UTF-8 without BOM; non-UTF-8 bytes are reported. |
| WOWP009 | Prefer an addon-owned confirm dialog over `StaticPopup_Show`. |

The Lua 5.1 check looks for `luac5.1` via `$LUAC51` and `PATH` (`luac5.1`, `luac51`, or a Lua 5.1 `luac`). If `luac5.1` is missing when `.lua` files are present, the review fails with a `WOW003` error so broken addons cannot receive a false `PASS` (set `LANE_CODER_ALLOW_MISSING_TOOLS=1` locally only if you explicitly want to downgrade missing tools to a warning). Static linting uses `luacheck` (Lua 5.1 with curated WoW Forever globals) and `ruff` (Python undefined-name `F821` and Pyflakes checks). Multi-lane reviews are supported in the CLI (`--lane a --lane b` or `--lane a,b`), HTTP API (`?lane=a,b` or JSON `"lanes": ["a", "b"]`), MCP tools (`lanes`), and the web dropdown (`All checkers (combined)`). Copied Markdown reports include a prompt-ready instruction header when issues are found, plus a plain-English `Why this matters` line for every rule.

## How to add a new lane in 10 minutes

1. Create a folder `lanes/my-lane/`.
2. Add `lane.yaml`:
   ```yaml
   name: my-lane
   title: My Lane
   description: What this lane reviews.
   version: 0.1.0
   tags: [example]
   ```
3. Add `system_prompt.md` describing the workflow the model should follow.
4. Add `rules.md` with a table of rule IDs and what each one checks.
5. Add `checks.py` with a `review_workspace(workspace)` function that returns a `ReviewReport`:
   ```python
   from pathlib import Path
   from lane_coder.lanes.models import Finding, ReviewReport

   def review_workspace(workspace):
       root = Path(workspace)
       findings = []
       if not (root / "README.md").exists():
           findings.append(Finding("MY001", "error", "README.md", "Missing README.md"))
       return ReviewReport("my-lane", str(root), not findings, findings, ["MY001"])
   ```
6. Try it: `lane-coder lanes`, then `lane-coder review --lane my-lane ./some-project`.

No changes to the core loop, providers, CLI, or MCP server are needed.

## Safety guardrails

- All file tools resolve paths through `WorkspaceSandbox`, which blocks `../` traversal, absolute paths outside the workspace, and symlink escapes.
- `run_shell` runs with the workspace as its working directory, has a timeout, and blocks network and destructive commands (`curl`, `wget`, `ssh`, `git push`, `sudo`, `rm -rf /`).
- `max_steps` caps the loop (default 12).
- No API keys are stored in the repo.

## License

MIT

## Hosted Web Checker and Docker

`lane-coder serve` starts a small web server (Python standard library only) with three ways to check a project:

| Endpoint | Who uses it | What it does |
| --- | --- | --- |
| `GET /` | People | A simple web page: drop a project folder or `.zip`, paste a public GitHub link, or paste one file, then press **Check My Project**. The report card shows **PASS** or **NEEDS FIXES**, split into **Must Fix (Hard Rules)** and **Good Practice Tips (Optional)**, with a **Copy Report for AI / Discord** button. |
| `POST /api/review` | Scripts | Accepts raw zip bytes (`Content-Type: application/zip`), or JSON `{"files": [{"path": "...", "content": "..."}]}`, or JSON `{"github_url": "https://github.com/owner/repo", "branch": "..."}`. Pick a lane with `?lane=NAME` or the `lane` field. Returns `passed`, `error_count`, `warning_count`, `findings`, and a ready-to-paste `markdown_report`. |
| `POST /mcp` | AI agents | Remote MCP over Streamable HTTP (JSON-RPC 2.0) with tools `list_lanes`, `inspect_lane`, and `review_files` (inline files or a public GitHub URL). |
| `GET /healthz`, `GET /api/lanes` | Hosting and clients | Liveness plus the lane list, and lane metadata with rule summaries. |

```bash
lane-coder serve --port 8080 --default-lane wow-forever-addon
# then open http://127.0.0.1:8080

curl -s -X POST -H "Content-Type: application/zip" \
  --data-binary @my-addon.zip http://127.0.0.1:8080/api/review

curl -s -X POST -H "Content-Type: application/json" \
  -d '{"lane": "general-python", "files": [{"path": "app.py", "content": "print(1)"}]}' \
  http://127.0.0.1:8080/api/review
```

The page title, subtitle, and rules come from the lane metadata, so the same server works for any lane. The default lane comes from `--default-lane` or `LANE_CODER_DEFAULT_LANE` (falls back to `general-python`), and the port comes from `--port` or `PORT`.

Safety limits: zip uploads are capped at 15 MB compressed, 25 MB unpacked, and 500 files; inline files at 500 files and 10 MB total. Paths with `..`, absolute paths, drive letters, and zip symlinks are rejected. GitHub links must match `https://github.com/<owner>/<repo>` exactly and are shallow cloned with hooks disabled and a 20 second timeout. Each client gets 20 checks per 60 seconds by default (`LANE_CODER_RATE_LIMIT`, `LANE_CODER_RATE_WINDOW`), every review runs in a temporary folder that is deleted afterwards, and each review runs in a child process with a 60 second limit (`LANE_CODER_REVIEW_TIMEOUT`) that never executes uploaded project tests.

### Docker

```bash
docker build -t lane-coder .
docker run --rm -p 8080:8080 lane-coder
# open http://localhost:8080
```

The image uses `python:3.13-slim`, installs `lua5.1` and `git`, runs as the non-root `appuser`, defaults to the `wow-forever-addon` lane, and has a health check on `/healthz`.

### Railway or Fly.io

Both platforms can build the `Dockerfile` directly and set `PORT` for you:

```bash
railway up                 # or: fly launch && fly deploy
```

Set `LANE_CODER_DEFAULT_LANE` to change the default checker. If the platform puts a proxy in front, set `LANE_CODER_TRUST_PROXY=1` so the rate limiter uses the real client IP from `X-Forwarded-For`.
