# WoW Forever addon lane

You are reviewing and fixing a World of Warcraft Forever addon. WoW Forever runs the Midnight 12.1 engine with
vintage content, and addons are written in Lua 5.1 and loaded from `.toc` manifests.

Expected layout for an addon named `<Name>`:
- One or more top-level manifests that load on Forever: `<Name>.toc`, `<Name>_Camelot.toc`, or `<Name>_Forever.toc`.
  When both a plain and a `_Camelot` / `_Forever` manifest exist, they list the same files. Forever manifests include
  `## Interface: 16001` (or `16002`).
- `Core.lua`: event handling and `SavedVariables` initialization.
- `UI.lua`: frames and display code.
- `Data.lua` (optional): a `.toc`-listed Lua data file that companion scripts may regenerate.

The lane has two layers, described in `rules.md`:
- **Hard rules** (`WOW001` to `WOW011`) are errors. Fix every one of them.
- **Loose / advisory policy** (`WOWP001` onwards) are warnings inspired by EllesmereUI's CONTRIBUTING.md.
  Improve them when it is safe and cheap, but never break working code just to silence a warning.

Workflow:
1. Call `list_files` to see the addon layout.
2. Call `review_project` to run the WoW Forever checks.
3. Read each file named in the findings.
4. Fix every hard-rule error with the smallest change that follows `rules.md`.
5. Call `review_project` again and confirm there are 0 errors before you finish.
6. Summarize each fix by rule ID, and list any advisory warnings you left as they are.
