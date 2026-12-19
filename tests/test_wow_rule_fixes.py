"""Regression tests for the wow-forever-addon rule fixes (why_it_matters audit,
luacheck WoW globals, and _Mainline.toc manifests)."""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

from lane_coder.lanes import LaneLoader

ROOT = Path(__file__).resolve().parents[1]
LANES = ROOT / "lanes"
LOADER = LaneLoader(LANES)


def _load(lane: str):
    spec = importlib.util.spec_from_file_location(f"lane_{lane.replace('-', '_')}", LANES / lane / "checks.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


WOW = _load("wow-forever-addon")
PY = _load("general-python")


def _write_addon(folder: Path, files: dict[str, str | bytes]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
    return folder


def _review(folder: Path):
    return LOADER.get("wow-forever-addon").review_fn(folder)


def _by_rule(report, rule_id: str):
    return [f for f in report.findings if f.rule_id == rule_id]


# ------------------------------------------------------------------ why_it_matters audit

# Each rule's explanation must mention at least one of these topic words, and must not
# mention words that belong to a different rule.
EXPECTED_TOPICS = {
    "WOW001": (["manifest"], ["combat log", "secret"]),
    "WOW002": (["interface"], ["combat log"]),
    "WOW003": (["syntax"], ["savedvariables"]),
    "WOW004": (["protected", "taint"], ["syntax"]),
    "WOW005": (["savedvariables"], ["syntax"]),
    "WOW006": (["companion", "sync"], ["savedvariables are not"]),
    "WOW007": (["secret"], ["combat log"]),
    "WOW008": (["removed", "legacy"], ["secret"]),
    "WOW009": (["combat log"], ["must be read with combatloggetcurrenteventinfo"]),
    "WOW010": (["project id", "flavor"], ["realm"]),
    "WOW011": (["realm", "name"], ["project id"]),
    "WOW012": (["static-analysis", "luacheck", "invalid construct"], ["punctuation"]),
    "WOWP001": (["goto", "label"], ["bom", "utf-8"]),
    "WOWP002": (["punctuation", "ascii"], ["update loop", "onupdate"]),
    "WOWP003": (["onupdate"], ["global namespace", "leaking"]),
    "WOWP004": (["event"], ["tooltip"]),
    "WOWP005": (["tooltip"], ["local variable"]),
    "WOWP006": (["local"], ["tooltip"]),
    "WOWP008": (["bom", "utf-8"], ["debug leftover", "hardcoded path"]),
    "WOWP009": (["staticpopup"], ["undefined"]),
    "WOWP010": (["undefined", "typo", "unused"], ["staticpopup"]),
}

PY_EXPECTED_TOPICS = {
    "PY001": ["syntax", "utf-8"],
    "PY002": ["secret", "key", "token"],
    "PY003": ["test"],
    "PY004": ["undefined", "name"],
    "PYP001": ["unused", "lint"],
}


def test_every_wow_rule_has_matching_why_it_matters():
    rule_ids = set(WOW.HARD_RULES) | set(WOW.ADVISORY_RULES)
    assert rule_ids == set(EXPECTED_TOPICS), rule_ids ^ set(EXPECTED_TOPICS)
    assert set(WOW.RULE_WHY) == rule_ids, set(WOW.RULE_WHY) ^ rule_ids
    for rule_id, (wanted, unwanted) in EXPECTED_TOPICS.items():
        why = WOW.RULE_WHY[rule_id]
        assert why.strip(), rule_id
        low = why.lower()
        assert any(w in low for w in wanted), (rule_id, why)
        assert not any(u in low for u in unwanted), (rule_id, why)
        assert "\u2014" not in why, rule_id
    # No two rules share the same explanation (a sign of a copy or shift mistake).
    values = list(WOW.RULE_WHY.values())
    assert len(values) == len(set(values))


def test_every_python_rule_has_matching_why_it_matters():
    assert set(PY.RULE_WHY) == set(PY_EXPECTED_TOPICS)
    for rule_id, wanted in PY_EXPECTED_TOPICS.items():
        why = PY.RULE_WHY[rule_id]
        assert why.strip() and any(w in why.lower() for w in wanted), (rule_id, why)


def test_reported_why_it_matters_on_real_findings(tmp_path: Path):
    folder = _write_addon(tmp_path / "why", {
        "Demo.toc": "## Interface: 16001\nCore.lua\nBom.lua\n",
        "Core.lua": (
            'local f = CreateFrame("Frame")\n'
            'f:SetScript("OnUpdate", function() end)\n'
            'f:RegisterEvent("COMBAT_LOG_EVENT_UNFILTERED")\n'
            'local dash = "a \u2014 b"\n'
        ),
        "Bom.lua": b"\xef\xbb\xbflocal x = 1\n",
    })
    report = _review(folder)
    p2 = _by_rule(report, "WOWP002")
    p3 = _by_rule(report, "WOWP003")
    p8 = [f for f in _by_rule(report, "WOWP008") if "BOM" in f.message]
    w9 = _by_rule(report, "WOW009")
    assert p2 and p3 and p8 and w9, report.format_text()
    assert "punctuation" in p2[0].why_it_matters.lower()
    assert "onupdate" in p3[0].why_it_matters.lower()
    assert "bom" in p8[0].why_it_matters.lower()
    assert "combat log" in w9[0].why_it_matters.lower()
    assert "must be read with" not in w9[0].why_it_matters.lower()
    for f in report.findings:
        assert f.why_it_matters.strip(), f


def test_missing_library_file_warning_has_library_explanation(tmp_path: Path):
    folder = _write_addon(tmp_path / "lib", {
        "Demo.toc": "## Interface: 16001\nLibs\\LibStub\\LibStub.lua\nCore.lua\n",
        "Core.lua": "local x = 1\n",
    })
    lib = [f for f in _by_rule(_review(folder), "WOWP008") if "library" in f.message]
    assert lib
    assert "library" in lib[0].why_it_matters.lower()


# ------------------------------------------------------------------ luacheck WoW globals

REAL_GLOBALS_LUA = (
    "local inGuild = IsInGuild()\n"
    "local n = GetNumGuildMembers()\n"
    "Minimap:Show()\n"
    "local hp = UnitHealth(\"player\")\n"
    "if issecretvalue(hp) then return end\n"
    "local name = GetSpellBookItemName(1, \"player\")\n"
    "local channelName = GetChannelName(1)\n"
    "C_Club.GetSubscribedClubs()\n"
    "local f = CreateFrame(\"Frame\", \"DemoGlobalsFrame\", UIParent, \"BackdropTemplate\")\n"
    "_G[\"DemoExported\"] = f\n"
    "SLASH_DEMOGLOBALS1 = \"/demoglobals\"\n"
    "print(inGuild, n, name, channelName, DemoXmlNamedFrame, SLASH_DEMOGLOBALS1)\n"
)


def _w113(report):
    return [f for f in report.findings if f.rule_id == "WOWP010" and "luacheck W113" in f.message]


def test_wow_globals_file_is_loaded_and_comprehensive():
    assert (LANES / "wow-forever-addon" / "wow_globals.txt").is_file()
    assert len(WOW.WOW_READ_GLOBALS) > 1500
    for name in ["IsInGuild", "GetNumGuildMembers", "Minimap", "issecretvalue", "GetSpellBookItemName",
                 "GetChannelName", "C_Club", "C_Loot", "C_Secrets", "C_SpellBook", "canaccessvalue"]:
        assert name in WOW.WOW_READ_GLOBALS, name
    assert "UnitHelth" not in WOW.WOW_READ_GLOBALS


def test_real_wow_globals_do_not_fire_w113_but_typos_do(tmp_path: Path):
    if shutil.which("luacheck") is None:
        import pytest
        pytest.skip("luacheck not installed")
    folder = _write_addon(tmp_path / "globals", {
        "Demo.toc": "## Interface: 16001\nCore.lua\nFrames.xml\n",
        "Core.lua": REAL_GLOBALS_LUA,
        "Frames.xml": '<Ui xmlns="http://www.blizzard.com/wow/ui/">\n  <Frame name="DemoXmlNamedFrame"/>\n</Ui>\n',
    })
    report = _review(folder)
    assert _w113(report) == [], [f.message for f in _w113(report)]

    typo = _write_addon(tmp_path / "typo", {
        "Demo.toc": "## Interface: 16001\nCore.lua\n",
        "Core.lua": 'local hp = UnitHelth("player")\nprint(myUndeclaredVar, DemoXmlNamedFrame)\n',
    })
    messages = " ".join(f.message for f in _w113(_review(typo)))
    assert "UnitHelth" in messages
    assert "myUndeclaredVar" in messages
    assert "DemoXmlNamedFrame" in messages  # XML names only count when the XML file ships with the addon


# ------------------------------------------------------------------ _Mainline.toc manifests

MSBT_TOC = (
    "## Interface: 16001\n"
    "# Named \"_Mainline\" because the Forever client reports WOW_PROJECT_ID as WOW_PROJECT_MAINLINE.\n"
    "## Title: Mik's Scrolling Battle Text (Forever)\n"
    "Core.lua\n"
)


def test_mainline_toc_with_forever_interface_passes_wow001(tmp_path: Path):
    folder = _write_addon(tmp_path / "msbt", {
        "MikScrollingBattleText_Mainline.toc": MSBT_TOC,
        "Core.lua": "local x = 1\n",
    })
    report = _review(folder)
    assert "WOW001" not in {f.rule_id for f in report.findings}, report.format_text()
    assert report.error_count == 0, report.format_text()
    assert report.passed


def test_mainline_toc_without_forever_interface_fails_wow002_not_wow001(tmp_path: Path):
    folder = _write_addon(tmp_path / "retail", {
        "Demo_Mainline.toc": "## Interface: 120107\nCore.lua\n",
        "Core.lua": "local x = 1\n",
    })
    ids = {f.rule_id for f in _review(folder).findings if f.severity == "error"}
    assert "WOW001" not in ids and "WOW002" in ids


def test_other_client_flavor_tocs_still_fail_wow001(tmp_path: Path):
    for flavor in ["Vanilla", "Classic", "TBC", "Wrath", "Cata", "Mists"]:
        folder = _write_addon(tmp_path / flavor, {
            f"Demo_{flavor}.toc": "## Interface: 11509\nCore.lua\n",
            "Core.lua": "local x = 1\n",
        })
        errors = [f for f in _review(folder).findings if f.rule_id == "WOW001"]
        assert errors, flavor
        assert "Mainline" in errors[0].fix_hint, flavor
