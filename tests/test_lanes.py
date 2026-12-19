from __future__ import annotations

from pathlib import Path

import pytest

from lane_coder.lanes import LaneLoader

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
LOADER = LaneLoader(ROOT / "lanes")


def rules(report) -> set[str]:
    return {f.rule_id for f in report.findings if f.severity == "error"}


def test_both_lanes_discovered():
    names = {lane.name for lane in LOADER.list_lanes()}
    assert {"general-python", "wow-forever-addon"} <= names
    for lane in LOADER.list_lanes():
        assert lane.review_fn is not None
        assert lane.system_prompt and lane.rules_markdown


def test_general_python_buggy_fixture_flags_syntax():
    report = LOADER.get("general-python").review_fn(FIXTURES / "python-buggy")
    assert not report.passed
    assert "PY001" in rules(report)
    assert any(f.file == "app.py" for f in report.findings)


def test_general_python_valid_fixture_passes():
    report = LOADER.get("general-python").review_fn(FIXTURES / "python-valid")
    assert report.passed, report.format_text()
    assert report.checks_run == ["PY001", "PY002", "PY003", "PY004", "PYP001"]


def test_general_python_secret_scan(tmp_path: Path):
    fake = "sk" + "-" + "A" * 24
    (tmp_path / "config.py").write_text(f'API_KEY = "{fake}"\n', encoding="utf-8")
    report = LOADER.get("general-python").review_fn(tmp_path)
    assert "PY002" in rules(report)


def test_general_python_failing_tests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Project tests only run when explicitly opted in.
    monkeypatch.setenv("LANE_CODER_RUN_PROJECT_TESTS", "1")
    monkeypatch.delenv("LANE_CODER_SKIP_PROJECT_TESTS", raising=False)
    (tmp_path / "test_fail.py").write_text("def test_bad():\n    assert False\n", encoding="utf-8")
    report = LOADER.get("general-python").review_fn(tmp_path)
    assert "PY003" in rules(report)


ALL_HARD_RULES = {f"WOW{i:03d}" for i in range(1, 12)}


def test_wow_buggy_fixture_catches_all_eleven_hard_rules():
    report = LOADER.get("wow-forever-addon").review_fn(FIXTURES / "wow-addon-buggy")
    assert not report.passed
    assert ALL_HARD_RULES <= rules(report), report.format_text()
    assert all(f.severity == "error" for f in report.findings if f.rule_id in ALL_HARD_RULES)


def test_wow_valid_fixture_passes_including_luac():
    from lane_coder.lanes import LaneLoader as _L

    lane_dir = ROOT / "lanes" / "wow-forever-addon"
    import importlib.util

    spec = importlib.util.spec_from_file_location("wow_checks_for_test", lane_dir / "checks.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.find_luac() is not None, "luac5.1 is required to verify the Lua 5.1 syntax check"
    report = _L(ROOT / "lanes").get("wow-forever-addon").review_fn(FIXTURES / "wow-addon-valid")
    assert report.passed, report.format_text()
    assert report.findings == []


def test_wow_protected_click_and_mismatched_tocs(tmp_path: Path):
    toc = "## Interface: 16001\n\nCore.lua\n"
    (tmp_path / "Demo.toc").write_text(toc, encoding="utf-8")
    (tmp_path / "Demo_Camelot.toc").write_text("## Interface: 16001\n\nCore.lua\nUI.lua\n", encoding="utf-8")
    (tmp_path / "Core.lua").write_text("StaticPopup1Button1:Click()\n", encoding="utf-8")
    (tmp_path / "UI.lua").write_text("local x = 1\n", encoding="utf-8")
    report = LOADER.get("wow-forever-addon").review_fn(tmp_path)
    assert {"WOW001", "WOW004"} <= rules(report)


def _wow_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("wow_checks_extra", ROOT / "lanes" / "wow-forever-addon" / "checks.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_addon(folder: Path, files: dict[str, str | bytes]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")
    return folder


def warnings(report) -> set[str]:
    return {f.rule_id for f in report.findings if f.severity == "warning"}


BASE_TOC = "## Interface: 16001\n## SavedVariables: DemoDB\n\nCore.lua\n"
GOOD_CORE = (
    'local ADDON_NAME = ...\n'
    'local f = CreateFrame("Frame")\n'
    'f:RegisterEvent("ADDON_LOADED")\n'
    'f:SetScript("OnEvent", function(_, event, name)\n'
    '    if event == "ADDON_LOADED" and name == ADDON_NAME then\n'
    '        if type(DemoDB) ~= "table" then DemoDB = {} end\n'
    '    end\n'
    'end)\n'
)


def test_wow_manifest_variants_and_conditions_do_not_false_fail(tmp_path: Path):
    review = LOADER.get("wow-forever-addon").review_fn
    # Only a _Camelot manifest, with conditions, backslashes, a parent-relative path, and a library toc.
    camelot_only = _write_addon(tmp_path / "camelot", {
        "Demo_Camelot.toc": "## Interface: 120107, 16001\nLibs\\LibStub\\LibStub.lua\nCore.lua [AllowLoadGameType camelot]\n..\\Other\\Shared.lua [AllowLoadTextLocale deDE]\n",
        "Core.lua": GOOD_CORE,
        "Libs/LibStub/LibStub.toc": "## Interface: 11509\nLibStub.lua\n",
        "Libs/LibStub/LibStub.lua": "LibStub = LibStub or {}\n",
    })
    report = review(camelot_only)
    assert "WOW001" not in rules(report) and "WOW002" not in rules(report), report.format_text()

    forever_only = _write_addon(tmp_path / "forever", {"Demo_Forever.toc": "## Interface: 16002\nCore.lua\n", "Core.lua": "local x = 1\n"})
    report = review(forever_only)
    assert "WOW001" not in rules(report) and "WOW002" not in rules(report), report.format_text()

    mainline_only = _write_addon(tmp_path / "mainline", {"Demo_Mainline.toc": "## Interface: 120107\nCore.lua\n", "Core.lua": "local x = 1\n"})
    # _Mainline.toc loads on WoW Forever, but Interface 120107 is not a Forever interface (WOW002).
    mainline_rules = rules(review(mainline_only))
    assert "WOW001" not in mainline_rules and "WOW002" in mainline_rules

    mismatch = _write_addon(tmp_path / "mismatch", {
        "Demo.toc": "## Interface: 16001\nCore.lua\nUI.lua\n",
        "Demo_Camelot.toc": "## Interface: 16001\nCore.lua [AllowLoadGameType camelot]\n",
        "Core.lua": "local x = 1\n", "UI.lua": "local y = 2\n",
    })
    assert "WOW001" in rules(review(mismatch))


def test_wow_saved_variables_accepts_legit_defaults(tmp_path: Path):
    review = LOADER.get("wow-forever-addon").review_fn
    core = (
        'local f = CreateFrame("Frame")\n'
        'f:RegisterEvent("ADDON_LOADED")\n'
        'DemoDB = DemoDB or {}\n'
        'if type(DemoDB.scale) ~= "number" then DemoDB.scale = 1 end\n'
        'function ResetDemo() DemoDB = nil end\n'
    )
    folder = _write_addon(tmp_path / "sv", {"Demo.toc": BASE_TOC, "Core.lua": core})
    assert "WOW005" not in rules(review(folder)), review(folder).format_text()


def test_wow_companion_read_only_savedvariables_is_allowed(tmp_path: Path):
    reader = (
        'from pathlib import Path\n'
        'SV = Path("WTF/Account/ACCT/SavedVariables/Auctionator.lua")\n'
        'text = SV.read_text(encoding="utf-8")\n'
        'with SV.open("r", encoding="utf-8") as fh:\n'
        '    data = fh.read()\n'
    )
    folder = _write_addon(tmp_path / "reader", {"Demo.toc": "## Interface: 16001\nCore.lua\n", "Core.lua": "local x = 1\n", "read_sv.py": reader})
    assert "WOW006" not in rules(LOADER.get("wow-forever-addon").review_fn(folder))


def test_wow_click_on_own_button_is_not_flagged(tmp_path: Path):
    folder = _write_addon(tmp_path / "click", {
        "Demo.toc": "## Interface: 16001\nCore.lua\n",
        "Core.lua": "DemoAddonButton:Click()\nlocal b = CreateFrame(\"Button\")\nb:Click()\n",
    })
    assert "WOW004" not in rules(LOADER.get("wow-forever-addon").review_fn(folder))
    folder2 = _write_addon(tmp_path / "click2", {
        "Demo.toc": "## Interface: 16001\nCore.lua\n",
        "Core.lua": "AuctionHouseFrame.BuyDialog.BidButton:Click()\nBrowseBuyoutButton:Click()\n",
    })
    assert "WOW004" in rules(LOADER.get("wow-forever-addon").review_fn(folder2))


def test_wow_removed_globals_ignore_namespaced_calls(tmp_path: Path):
    folder = _write_addon(tmp_path / "cns", {
        "Demo.toc": "## Interface: 16001\nCore.lua\n",
        "Core.lua": "local a = C_Item.GetItemInfo(1)\nlocal b = C_Spell.GetSpellInfo(2)\nlocal c = C_AddOns.IsAddOnLoaded(\"X\")\n",
    })
    assert "WOW008" not in rules(LOADER.get("wow-forever-addon").review_fn(folder))


def test_wow_secret_guarded_file_passes(tmp_path: Path):
    folder = _write_addon(tmp_path / "secret", {
        "Demo.toc": "## Interface: 16001\nCore.lua\n",
        "Core.lua": "local hp = UnitHealth(\"player\")\nif issecretvalue(hp) then return end\nif hp > 0 then print(hp) end\n",
    })
    assert "WOW007" not in rules(LOADER.get("wow-forever-addon").review_fn(folder))


def test_wow_non_utf8_and_bom_are_advisory(tmp_path: Path):
    folder = _write_addon(tmp_path / "enc", {
        "Demo.toc": "## Interface: 16001\nCore.lua\nLocale.lua\n",
        "Core.lua": b"\xef\xbb\xbflocal x = 1\n",
        "Locale.lua": b'local L = "caf\xe9"\n',
    })
    report = LOADER.get("wow-forever-addon").review_fn(folder)
    assert "WOWP008" in warnings(report)
    assert report.passed, report.format_text()


def test_wow_advisory_warnings_do_not_fail_review(tmp_path: Path):
    folder = _write_addon(tmp_path / "advisory", {
        "Demo.toc": "## Interface: 16001\nCore.lua\n",
        "Core.lua": (
            'local f = CreateFrame("Frame")\n'
            'f:RegisterEvent("BAG_UPDATE")\n'
            'f:SetScript("OnUpdate", function() end)\n'
            'GameTooltip:HookScript("OnTooltipSetItem", function() end)\n'
        ),
    })
    report = LOADER.get("wow-forever-addon").review_fn(folder)
    assert report.passed, report.format_text()
    assert report.error_count == 0
    assert {"WOWP003", "WOWP004", "WOWP005"} <= warnings(report), report.format_text()
    assert all(w.startswith("WOWP") for w in warnings(report))


def test_wow_goto_is_advisory_warning(tmp_path: Path):
    folder = _write_addon(tmp_path / "goto", {
        "Demo.toc": "## Interface: 16001\nCore.lua\n",
        "Core.lua": "local x = 1 -- goto skip and ::skip:: are Lua 5.2 syntax\ngoto skip\n::skip::\n",
    })
    report = LOADER.get("wow-forever-addon").review_fn(folder)
    assert "WOWP001" in warnings(report), report.format_text()
