# WoW Forever addon lane rules (Midnight 12.1 engine, Interface 16001)

This lane has two layers:

- **Hard rules (errors, `WOW001` to `WOW011`)**: verified WoW Forever quirks. Any error makes the review fail.
- **Loose / advisory policy (warnings, `WOWP001` onwards)**: good practice inspired by the EllesmereUI
  [CONTRIBUTING.md](https://github.com/EllesmereGaming/EllesmereUI/blob/main/.github/CONTRIBUTING.md) and WoW Forever
  habits. Warnings never fail a review; they are suggestions, not acceptance criteria for every addon.

## Hard rules (errors)

| Rule | What it checks |
| --- | --- |
| WOW001 | Manifest validity. Plain `<Name>.toc`, `<Name>_Camelot.toc`, `<Name>_Forever.toc`, and `<Name>_Mainline.toc` are all valid names. Embedded library manifests (`Libs/`, `libs/`, `External/`) are ignored. At least one top-level manifest must load on WoW Forever (plain, `_Camelot`, `_Forever`, or `_Mainline`, because the Forever client reports itself as Mainline and loads `<Name>_Mainline.toc`). Inline load conditions such as `[AllowLoadGameType camelot]` are stripped before paths are checked, `\` separators are normalized, and `..\` parent-relative paths that point outside the addon folder are skipped instead of failing. If both a plain `.toc` and a `_Camelot.toc` or `_Forever.toc` exist, their file lists must agree (ignoring condition tags). Every listed `.lua` or `.xml` file must exist. |
| WOW002 | Interface version. Forever-targeted manifests (plain, `_Camelot`, `_Forever`, `_Mainline`) must include `16001`, or `16002` for Forever test builds, either alone or in a comma-separated list such as `120107, 16001`. Manifests for other clients (`_Vanilla`, `_Classic`, `_TBC`, ...) are not checked. |
| WOW003 | Lua 5.1 syntax. Every `.lua` file is compiled with `luac5.1` (fallbacks: `luac51`). Files are read safely, so non-UTF-8 locale files never crash the reviewer. A leading UTF-8 BOM is skipped for the syntax check and reported as advisory WOWP008. |
| WOW004 | Protected `#hwevent` and taint actions. Flags protected auction house calls (`C_AuctionHouse.PlaceBid`, `StartCommoditiesPurchase`, `PostItem`, `PostCommodity`, `CancelAuction`, `ConfirmPostItem`, `ConfirmPostCommodity`) unless the call is a `type()` probe, a `hooksecurefunc` target, or documented nearby as hardware-click only. Flags scripted `:Click()` on Blizzard frames (`AuctionHouseFrame...`, `BrowseBuyoutButton`, `BidButton`, `BuyoutButton`, `StaticPopupNButtonN`, ...), not an addon's own buttons. Flags Blizzard panel calls from addon code (`ToggleCharacter`, `OpenWorldMap`, `OpenAllBags`, `ShowUIPanel`, `WorldMapFrame:SetMapID`) as taint risks. |
| WOW005 | SavedVariables hygiene. When a manifest declares `## SavedVariables:`, the addon must initialize it on `ADDON_LOADED` (or declare `## LoadSavedVariablesFirst: 1`) and check it with `type(...)`. Legitimate `DB = DB or {}` defaults and `DB = nil` resets are accepted, especially when paired with per-field `type(...)` checks. Blind overwrites such as `DB = {}` are flagged. |
| WOW006 | Companion-script pipeline. Python, PowerShell, shell, or batch scripts shipped with the addon must not **write** to `WTF/.../SavedVariables` (`open(..., "w")`, `write_text`, `OUTPUT_PATH = '...SavedVariables...'` followed by a write, `>`, `Out-File`, `Set-Content`). Scripts that only **read** a SavedVariables file are fine. Generated data belongs in a `.toc`-listed Lua data file such as `Data.lua`. |
| WOW007 | Secret-value guards (Midnight 12.1 engine). Flags unguarded operations (comparisons, math, boolean checks, `#`, indexing) on secret-capable values: chat event arguments, `C_UnitAuras` data, `UnitHealth` / `UnitPower` (and max variants), `GetRaidTargetIndex`, and `C_TooltipInfo` tooltip data, when the file never uses `issecretvalue`, `canaccessvalue`, `C_Secrets.ShouldAurasBeSecret()`, or an `IsSecret` helper. |
| WOW008 | Removed Classic globals. Flags bare calls to globals removed on Forever / Mainline 12.1: `GetItemInfo`, `GetItemInfoInstant`, `GetSpellInfo`, `GetSpellCooldown`, `GetItemCooldown`, `UnitAura`, `GetContainerItemInfo`, `IsAddOnLoaded`, `GetAddOnMetadata`, `SetDesaturation`, `GetMouseFocus`, `EasyMenu`, `GetQuestLogTitle`, `GetNumQuestLogEntries`, and `BACKDROP_TOOLTIP_*` templates. Namespaced forms such as `C_Item.GetItemInfo(` are never flagged, and safe local aliases (`local GetItemInfo = C_Item.GetItemInfo or GetItemInfo`) or `if GetItemInfo then` guards are accepted. |
| WOW009 | Combat log restriction. Flags `COMBAT_LOG_EVENT_UNFILTERED` registration and `CombatLogGetCurrentEventInfo(` calls, which never deliver data to addons on Forever. Use `C_DamageMeter` or `UNIT_COMBAT` instead. |
| WOW010 | Flavor detection traps. Flags `WOW_PROJECT_ID == WOW_PROJECT_MAINLINE` (or `== 1`) used without an interface check, `interface >= 100000` (false on `16001`), and "starts with 1" interface checks (they also match Classic Era `11509`). |
| WOW011 | Name and realm assumptions. Flags `local name, realm = UnitName(` (on Forever `UnitName` returns `firstName, surname`, not a realm) and keying tables directly by `GetRealmName()` without a fallback (it can return `""`). |

## Loose / advisory policy (warnings)

Inspired by EllesmereUI's CONTRIBUTING.md, whose own acceptance criteria are strict for EllesmereUI PRs but are treated
here as good practice that other addons may reasonably weigh differently.

| Rule | Advisory | Grounding |
| --- | --- | --- |
| WOWP001 | Lua 5.1 only: avoid `goto` and `::labels::`. | CONTRIBUTING "Code style: Lua 5.1 only. No goto, no ::labels::." |
| WOWP002 | ASCII only in code, comments, and strings: no em dashes, en dashes, or curly quotes (locale files are skipped). | CONTRIBUTING "Code style: ASCII only ... No em dashes, no curly quotes." |
| WOWP003 | Prefer event-driven updates over `OnUpdate` polling; keep opted-in features cheap. | CONTRIBUTING criterion 3 "Low cost when enabled ... event-driven, never OnUpdate polling". |
| WOWP004 | Register non-lifecycle events through `pcall(frame.RegisterEvent, frame, event)` or after `C_EventUtils.IsEventValid(event)`, so an event missing on one client cannot raise a Lua error. | CONTRIBUTING criterion 4 "Any feature that can cause lua errors in any way will be rejected" and criterion 5 (two clients, one codebase). |
| WOWP005 | Use `TooltipDataProcessor.AddTooltipPostCall` instead of hooking Classic `OnTooltipSetItem` / `OnTooltipSetSpell`. | CONTRIBUTING criterion 5 "do not reference APIs ... that Midnight replaced". |
| WOWP006 | Lua 5.1 allows at most 200 local variables per function; keep top-level locals well under that. | Lua 5.1 limit, alongside the CONTRIBUTING "Lua 5.1 only" rule. |
| WOWP008 | Save `.lua`, `.toc`, and `.xml` files as UTF-8 without a BOM; non-UTF-8 bytes are reported here. | Encoding safety for the packaging pipeline (CONTRIBUTING notes multi-byte characters can corrupt there). |
| WOWP009 | Prefer an addon-owned confirmation dialog over `StaticPopup_Show`. | CONTRIBUTING "confirmations use EllesmereUI:ShowConfirmPopup, never StaticPopup_Show". |

Other CONTRIBUTING guidance is process advice for reviewers and AI assistants rather than something a static check can
verify: zero cost unless enabled, new settings default off, focused PRs, original code only, and brief comments.

## SavedVariables pattern

```lua
local ADDON_NAME, ns = ...

function ns.InitDB()
    if type(SampleAddonDB) ~= "table" then
        SampleAddonDB = {}
    end
    if type(SampleAddonDB.scale) ~= "number" then
        SampleAddonDB.scale = 1.0
    end
end

local frame = CreateFrame("Frame")
frame:RegisterEvent("ADDON_LOADED")
frame:SetScript("OnEvent", function(_, event, name)
    if event == "ADDON_LOADED" and name == ADDON_NAME then
        ns.InitDB()
    end
end)
```

## Companion data file pattern

```lua
SampleAddonData = {
    ["example"] = 1,
}
```
