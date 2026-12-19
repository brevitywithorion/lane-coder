"""Regression tests for the wow-forever-addon false-positive refinements.

Each refinement has safe patterns that must no longer be errors and unsafe patterns that must
still be reported as errors, so the rules are not weakened for real bugs.
"""
from __future__ import annotations

from pathlib import Path

from lane_coder.lanes import LaneLoader

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
LOADER = LaneLoader(ROOT / "lanes")
REVIEW = LOADER.get("wow-forever-addon").review_fn


def write_addon(folder: Path, files: dict[str, str]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return folder


def errors(report, rule: str) -> list:
    return [f for f in report.findings if f.rule_id == rule and f.severity == "error"]


TOC = "## Interface: 16001\nCore.lua\n"


# ------------------------------------------------------------------ WOW008 module polyfill aliases

POLY_CORE = '''local mod = {}
local modName = "PolyAddon"
_G[modName] = mod

local function _GetSpellInfo(...)
    local ok, info = pcall(C_Spell.GetSpellInfo, ...)
    if not ok or not info then return nil end
    return info.name
end

local GetSpellInfo = (C_Spell and C_Spell.GetSpellInfo) and _GetSpellInfo or GetSpellInfo
mod.GetSpellInfo = GetSpellInfo
'''

UNSAFE_POLY_CORE = '''local mod = {}
local modName = "PolyAddon"
_G[modName] = mod

local function _Plain(...)
    return nil
end

mod.GetSpellInfo = _Plain
'''


def test_wow008_module_polyfill_alias_is_safe(tmp_path: Path):
    folder = write_addon(tmp_path / "poly", {
        "Poly.toc": "## Interface: 16001\nCore.lua\nOther.lua\n",
        "Core.lua": POLY_CORE,
        "Other.lua": 'local GetSpellInfo = PolyAddon.GetSpellInfo\nlocal function f(id)\n    return GetSpellInfo(id)\nend\n',
    })
    assert not errors(REVIEW(folder), "WOW008")


def test_wow008_alias_to_wrapper_without_c_api_still_fails(tmp_path: Path):
    folder = write_addon(tmp_path / "polybad", {
        "Poly.toc": "## Interface: 16001\nCore.lua\nOther.lua\n",
        "Core.lua": UNSAFE_POLY_CORE,
        "Other.lua": 'local GetSpellInfo = PolyAddon.GetSpellInfo\nlocal function f(id)\n    return GetSpellInfo(id)\nend\n',
    })
    assert errors(REVIEW(folder), "WOW008")


def test_wow008_unaliased_global_call_still_fails_even_with_wrapper(tmp_path: Path):
    folder = write_addon(tmp_path / "polynone", {
        "Poly.toc": "## Interface: 16001\nCore.lua\nOther.lua\n",
        "Core.lua": POLY_CORE,
        "Other.lua": 'local function f(id)\n    return GetSpellInfo(id)\nend\n',
    })
    assert errors(REVIEW(folder), "WOW008")


# ------------------------------------------------------------------ WOW008 wider guard lookback

GUARDED_FAR = '''local function scan(list)
    if type(C_Spell) == "table" and type(C_Spell.GetSpellCooldown) == "function" then
        for i = 1, #list do
            local info = C_Spell.GetSpellCooldown(list[i])
            if info then
                print(info.startTime)
            end
        end
    elseif type(GetSpellCooldown) == "function" then
        for i = 1, #list do
            local spell = list[i]
            if spell then
                local start, duration = GetSpellCooldown(spell)
                print(start, duration)
            end
        end
    end
end
'''

UNGUARDED_AFTER_BLOCK = '''local function scan(list)
    if type(GetSpellCooldown) == "function" then
        print("available")
    end
    for i = 1, #list do
        local start = GetSpellCooldown(list[i])
        print(start)
    end
end
'''

NEGATIVE_GUARD = '''local function scan(id)
    if type(GetSpellCooldown) ~= "function" then
        local start = GetSpellCooldown(id)
        print(start)
    end
end
'''

ELSE_BRANCH = '''local function scan(id)
    if type(GetSpellCooldown) == "function" then
        print("available")
    else
        local start = GetSpellCooldown(id)
        print(start)
    end
end
'''


def test_wow008_guard_in_enclosing_elseif_passes(tmp_path: Path):
    folder = write_addon(tmp_path / "guard", {"Core.toc": TOC, "Core.lua": GUARDED_FAR})
    assert not errors(REVIEW(folder), "WOW008")


def test_wow008_call_after_guard_block_still_fails(tmp_path: Path):
    folder = write_addon(tmp_path / "after", {"Core.toc": TOC, "Core.lua": UNGUARDED_AFTER_BLOCK})
    assert errors(REVIEW(folder), "WOW008")


def test_wow008_negative_guard_still_fails(tmp_path: Path):
    folder = write_addon(tmp_path / "neg", {"Core.toc": TOC, "Core.lua": NEGATIVE_GUARD})
    assert errors(REVIEW(folder), "WOW008")


def test_wow008_else_branch_of_guard_still_fails(tmp_path: Path):
    folder = write_addon(tmp_path / "elseb", {"Core.toc": TOC, "Core.lua": ELSE_BRANCH})
    assert errors(REVIEW(folder), "WOW008")


def test_wow008_plain_unguarded_call_still_fails(tmp_path: Path):
    folder = write_addon(tmp_path / "plain", {"Core.toc": TOC, "Core.lua": "local n = GetItemInfo(6948)\nprint(n)\n"})
    assert errors(REVIEW(folder), "WOW008")


# ------------------------------------------------------------------ WOW005 SavedVariables

SV_TOC = "## Interface: 16001\n## SavedVariables: DemoDB\nCore.lua\n"

SV_NESTED_GUARD = '''local f = CreateFrame("Frame")
f:RegisterEvent("ADDON_LOADED")
function ApplyDefaults()
    if type(DemoDB) ~= "table" then
        if type(OldDB) == "table" then
            DemoDB = OldDB
        else
            DemoDB = {}
        end
    end
    OldDB = nil
end
'''

SV_UNGUARDED_AFTER = '''local f = CreateFrame("Frame")
f:RegisterEvent("ADDON_LOADED")
function ApplyDefaults()
    if type(DemoDB) ~= "table" then
        print("missing")
    end
    DemoDB = {}
end
'''


def test_wow005_enclosing_guard_several_lines_above_passes(tmp_path: Path):
    folder = write_addon(tmp_path / "svguard", {"Core.toc": SV_TOC, "Core.lua": SV_NESTED_GUARD})
    assert not errors(REVIEW(folder), "WOW005")


def test_wow005_unguarded_overwrite_after_guard_block_still_fails(tmp_path: Path):
    folder = write_addon(tmp_path / "svafter", {"Core.toc": SV_TOC, "Core.lua": SV_UNGUARDED_AFTER})
    assert any("Blind" in f.message for f in errors(REVIEW(folder), "WOW005"))


def test_wow005_top_level_blind_overwrite_still_fails(tmp_path: Path):
    core = 'local f = CreateFrame("Frame")\nf:RegisterEvent("ADDON_LOADED")\nDemoDB = {}\n'
    folder = write_addon(tmp_path / "svtop", {"Core.toc": SV_TOC, "Core.lua": core})
    assert any("Blind" in f.message for f in errors(REVIEW(folder), "WOW005"))


DYNAMIC_TOC = "## Interface: 16001\n## SavedVariables: DynDB\nCore.lua\nReset.lua\n"
DYNAMIC_CORE = '''local SV_NAME = "DynDB"
local db
local f = CreateFrame("Frame")
f:RegisterEvent("ADDON_LOADED")
f:SetScript("OnEvent", function()
    db = _G[SV_NAME]
    if not db then
        db = {}
        _G[SV_NAME] = db
    end
end)
'''


def test_wow005_nil_reset_with_dynamic_init_passes(tmp_path: Path):
    folder = write_addon(tmp_path / "svnil", {
        "Core.toc": DYNAMIC_TOC,
        "Core.lua": DYNAMIC_CORE,
        "Reset.lua": "local function ResetAll()\n    DynDB = nil\n    ReloadUI()\nend\n",
    })
    assert not errors(REVIEW(folder), "WOW005")


def test_wow005_nil_reset_without_dynamic_init_still_fails(tmp_path: Path):
    folder = write_addon(tmp_path / "svnil2", {
        "Core.toc": DYNAMIC_TOC,
        "Core.lua": 'local f = CreateFrame("Frame")\nf:RegisterEvent("ADDON_LOADED")\n',
        "Reset.lua": "local function ResetAll()\n    DynDB = nil\n    ReloadUI()\nend\n",
    })
    assert errors(REVIEW(folder), "WOW005")


def test_wow005_other_literal_use_with_dynamic_init_still_fails(tmp_path: Path):
    folder = write_addon(tmp_path / "svnil3", {
        "Core.toc": DYNAMIC_TOC,
        "Core.lua": DYNAMIC_CORE,
        "Reset.lua": "local function ResetAll()\n    DynDB = nil\nend\nlocal x = DynDB.foo\n",
    })
    assert errors(REVIEW(folder), "WOW005")


# ------------------------------------------------------------------ WOW007 secret values

def chat_addon(event: str, body: str) -> dict[str, str]:
    return {"Core.toc": TOC, "Core.lua": (
        'local f = CreateFrame("Frame")\n'
        f'f:RegisterEvent("{event}")\n'
        'f:SetScript("OnEvent", function(self, event, prefix, message, channel, sender)\n'
        f'    if event == "{event}" then\n'
        f'        {body}\n'
        '    end\n'
        'end)\n'
    )}


def test_wow007_addon_message_concat_passes(tmp_path: Path):
    folder = write_addon(tmp_path / "addon", chat_addon(
        "CHAT_MSG_ADDON", 'print("spy " .. tostring(prefix) .. " " .. tostring(message))'))
    assert not errors(REVIEW(folder), "WOW007")


def test_wow007_chat_concat_and_tostring_pass(tmp_path: Path):
    folder = write_addon(tmp_path / "concat", chat_addon(
        "CHAT_MSG_SAY", 'print("said " .. tostring(message))'))
    assert not errors(REVIEW(folder), "WOW007")


def test_wow007_chat_comparison_still_fails(tmp_path: Path):
    folder = write_addon(tmp_path / "cmp", chat_addon("CHAT_MSG_SAY", 'if message == "hi" then print(sender) end'))
    assert errors(REVIEW(folder), "WOW007")


def test_wow007_chat_length_still_fails(tmp_path: Path):
    folder = write_addon(tmp_path / "len", chat_addon("CHAT_MSG_WHISPER", 'if #message > 3 then print(sender) end'))
    assert errors(REVIEW(folder), "WOW007")


def test_wow007_unit_health_compare_still_fails(tmp_path: Path):
    folder = write_addon(tmp_path / "hp", {"Core.toc": TOC, "Core.lua": 'local hp = UnitHealth("player")\nif hp > 0 then print(hp) end\n'})
    assert errors(REVIEW(folder), "WOW007")


# ------------------------------------------------------------------ WOW009 combat log

RESTRICTED_CORE = '''local mod = {}
local isRestricted = true
mod.isRestricted = isRestricted

local function RegisterCombatLogEvent(frame)
    if mod.isRestricted then
        return
    end
    local function attempt()
        frame:RegisterEvent("COMBAT_LOG_EVENT_UNFILTERED")
    end
    attempt()
end
mod.RegisterCombatLogEvent = RegisterCombatLogEvent
'''

RESTRICTED_HANDLER = '''function Handler()
    ParseLogMessage(CombatLogGetCurrentEventInfo())
end
'''

UNRESTRICTED_CORE = RESTRICTED_CORE.replace("local isRestricted = true", "local isRestricted = false")


def test_wow009_restricted_registration_is_warning_not_error(tmp_path: Path):
    folder = write_addon(tmp_path / "cleu", {
        "Core.toc": "## Interface: 16001\nCore.lua\nHandler.lua\n",
        "Core.lua": RESTRICTED_CORE,
        "Handler.lua": RESTRICTED_HANDLER,
    })
    report = REVIEW(folder)
    assert not errors(report, "WOW009")
    assert any(f.rule_id == "WOW009" and f.severity == "warning" for f in report.findings)


def test_wow009_flag_false_still_fails(tmp_path: Path):
    folder = write_addon(tmp_path / "cleu2", {
        "Core.toc": "## Interface: 16001\nCore.lua\nHandler.lua\n",
        "Core.lua": UNRESTRICTED_CORE,
        "Handler.lua": RESTRICTED_HANDLER,
    })
    assert errors(REVIEW(folder), "WOW009")


def test_wow009_restricted_flag_but_unguarded_registration_still_fails(tmp_path: Path):
    folder = write_addon(tmp_path / "cleu3", {
        "Core.toc": "## Interface: 16001\nCore.lua\nOther.lua\n",
        "Core.lua": "local isRestricted = true\n",
        "Other.lua": 'local f = CreateFrame("Frame")\nf:RegisterEvent("COMBAT_LOG_EVENT_UNFILTERED")\n',
    })
    assert errors(REVIEW(folder), "WOW009")


def test_wow009_unguarded_registration_still_fails(tmp_path: Path):
    folder = write_addon(tmp_path / "cleu4", {
        "Core.toc": TOC,
        "Core.lua": 'local f = CreateFrame("Frame")\nf:RegisterEvent("COMBAT_LOG_EVENT_UNFILTERED")\n',
    })
    assert errors(REVIEW(folder), "WOW009")


def test_buggy_fixture_still_catches_real_errors():
    report = REVIEW(FIXTURES / "wow-addon-buggy")
    found = {f.rule_id for f in report.findings if f.severity == "error"}
    assert {"WOW005", "WOW007", "WOW008", "WOW009"} <= found
    assert not report.passed
