# General Python lane rules

| Rule | Severity | What it checks |
| --- | --- | --- |
| PY001 | error | Every `.py` file parses cleanly (`ast.parse`). Syntax errors are reported with file and line. |
| PY002 | error | No hardcoded secrets in text files, such as OpenAI-style `sk-` keys, Google `AIza` keys, GitHub `ghp_` tokens, AWS `AKIA` access keys, or Slack `xox` tokens. |
| PY003 | error | If the project has tests (`tests/` folder or `test_*.py` / `*_test.py` files), `pytest` must pass. Projects without tests skip this check cleanly. |

## Working conventions
- Prefer small, reviewable diffs over rewrites.
- Run the reviewer before and after edits.
- Never commit secrets. Read credentials from environment variables instead.
- Keep new code compatible with Python 3.11+.
