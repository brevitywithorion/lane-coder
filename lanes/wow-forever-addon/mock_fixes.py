"""Deterministic mock-mode fixes for the wow-forever-addon fixture defects."""

from __future__ import annotations

TOC_TEXT = (
    "## Interface: 16001\n"
    "## Title: SampleAddon\n"
    "## Author: Orion Wills\n"
    "## Version: 0.1.0\n"
    "## Notes: Demo addon showing WoW Forever pipeline structure.\n"
    "## SavedVariables: SampleAddonDB\n\n"
    "Data.lua\n"
    "Core.lua\n"
    "UI.lua\n"
    "Engine.lua\n"
)

CORE_TEXT = (
    "local ADDON_NAME, ns = ...\n\n"
    "function ns.InitDB()\n"
    "    if type(SampleAddonDB) ~= \"table\" then\n"
    "        SampleAddonDB = {}\n"
    "    end\n"
    "    if type(SampleAddonDB.scale) ~= \"number\" then\n"
    "        SampleAddonDB.scale = 1.0\n"
    "    end\n"
    "end\n\n"
    "local frame = CreateFrame(\"Frame\")\n"
    "frame:RegisterEvent(\"ADDON_LOADED\")\n"
    "frame:SetScript(\"OnEvent\", function(_, event, name)\n"
    "    if event == \"ADDON_LOADED\" and name == ADDON_NAME then\n"
    "        ns.InitDB()\n"
    "    end\n"
    "end)\n"
)

ENGINE_TEXT = (
    "local ADDON_NAME, ns = ...\n\n"
    "-- Midnight 12.1 engine safe versions of the sample helpers.\n"
    "local function IsSecret(v)\n"
    "    if type(issecretvalue) ~= \"function\" then\n"
    "        return false\n"
    "    end\n"
    "    local ok, secret = pcall(issecretvalue, v)\n"
    "    return ok and secret == true\n"
    "end\n"
    "ns.IsSecret = IsSecret\n\n"
    "function ns.OnChat(self, event, msg, sender)\n"
    "    if event == \"CHAT_MSG_WHISPER\" then\n"
    "        if IsSecret(msg) then\n"
    "            return\n"
    "        end\n"
    "        if msg == \"hello\" then\n"
    "            ns.Greet(sender)\n"
    "        end\n"
    "    end\n"
    "end\n\n"
    "function ns.HealthPercent(unit)\n"
    "    local hp = UnitHealth(unit)\n"
    "    local hpMax = UnitHealthMax(unit)\n"
    "    if IsSecret(hp) or IsSecret(hpMax) then\n"
    "        return nil\n"
    "    end\n"
    "    if hp > 0 and hpMax > 0 then\n"
    "        return hp / hpMax\n"
    "    end\n"
    "    return 0\n"
    "end\n\n"
    "local GetItemInfo = (C_Item and C_Item.GetItemInfo) or GetItemInfo\n\n"
    "function ns.ItemLabel(id)\n"
    "    local name = GetItemInfo(id)\n"
    "    return name or (\"item \" .. tostring(id))\n"
    "end\n\n"
    "function ns.StartCombatCapture(frame)\n"
    "    pcall(frame.RegisterEvent, frame, \"UNIT_COMBAT\")\n"
    "end\n\n"
    "function ns.IsForever()\n"
    "    local interface = select(4, GetBuildInfo())\n"
    "    return interface == 16001 or interface == 16002\n"
    "end\n\n"
    "function ns.PlayerKey()\n"
    "    local name, surname = UnitName(\"player\")\n"
    "    return name, surname\n"
    "end\n\n"
    "function ns.RealmBucket()\n"
    "    local realm = GetRealmName()\n"
    "    if not realm or realm == \"\" then\n"
    "        realm = \"Unknown\"\n"
    "    end\n"
    "    SampleAddonDB.byRealm = SampleAddonDB.byRealm or {}\n"
    "    return SampleAddonDB.byRealm[realm]\n"
    "end\n"
)


def _edit(call_id: str, path: str, old: str, new: str) -> dict:
    return {"id": call_id, "name": "edit_file", "arguments": {"path": path, "old_str": old, "new_str": new}}


def plan_fixes(findings: list[dict]) -> list[dict]:
    """Return edit_file tool call specs that repair known planted defects."""
    calls: list[dict] = []
    rule_ids = {f.get("rule_id") for f in findings if f.get("severity", "error") == "error"}

    if "WOW002" in rule_ids:
        toc_file = next((f["file"] for f in findings if f.get("rule_id") == "WOW002"), "SampleAddon.toc")
        calls.append(_edit("mock_fix_iface", toc_file, "## Interface: 11404", "## Interface: 16001"))
    if "WOW001" in rule_ids:
        calls.append(_edit("mock_fix_base_toc", "SampleAddon.toc", "",
                           TOC_TEXT.replace("## Interface: 16001", "## Interface: 16001", 1)))
        calls.append(_edit("mock_fix_camelot", "SampleAddon_Camelot.toc", "", TOC_TEXT))
    if "WOW003" in rule_ids or "WOW004" in rule_ids or "WOW005" in rule_ids:
        calls.append(_edit("mock_fix_core", "Core.lua", "", CORE_TEXT))
    if "WOW006" in rule_ids:
        calls.append(_edit("mock_fix_sync", "sync.py",
                           "OUTPUT_PATH = 'WTF/Account/SavedVariables/SampleAddon.lua'",
                           "OUTPUT_PATH = 'Data.lua'"))
    if rule_ids & {"WOW007", "WOW008", "WOW009", "WOW010", "WOW011"}:
        engine = next((f["file"] for f in findings if f.get("rule_id") in
                       {"WOW007", "WOW008", "WOW009", "WOW010", "WOW011"}), "Engine.lua")
        calls.append(_edit("mock_fix_engine", engine, "", ENGINE_TEXT))
    return calls
