"""Structural and pipeline reviewer for the wow-forever-addon lane.

Hard rules (severity "error", WOW001 to WOW011) fail a review.
Advisory policy (severity "warning", WOWP001 onwards), inspired by the EllesmereUI
CONTRIBUTING.md guide and WoW Forever best practices, never fails a review.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from lane_coder.lanes.models import Finding, ReviewReport

LANE_NAME = "wow-forever-addon"
FOREVER_INTERFACES = {"16001", "16002"}
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".tools", "node_modules"}
LIB_DIRS = {"libs", "lib", "external", "externals", "embeds"}
FLAVOR_SUFFIXES = ("_Camelot", "_Forever", "_Mainline", "_Vanilla", "_Classic", "_TBC", "_Wrath",
                   "_Cata", "_Mists", "_Standard")
# The WoW Forever client reports itself as Mainline, so it loads <Name>_Mainline.toc.
FOREVER_FLAVORS = {"base", "Camelot", "Forever", "Mainline"}

HARD_RULES = [f"WOW{i:03d}" for i in range(1, 13)]
ADVISORY_RULES = [f"WOWP{i:03d}" for i in range(1, 11) if i != 7]
MAX_LUACHECK_FILES = 200
MAX_LUACHECK_WARNINGS = 40

RULE_WHY: dict[str, str] = {
    "WOW001": "WoW only loads an addon through a .toc manifest it recognizes. A missing manifest, a manifest for another client only, or a listed file that does not exist means files are skipped or the addon does not load at all.",
    "WOW002": "WoW Forever ignores or marks addons out of date unless the .toc Interface version includes 16001 (or 16002).",
    "WOW003": "WoW runs Lua 5.1; any syntax error stops the entire file from loading in game.",
    "WOW004": "Calling protected Blizzard actions or clicking Blizzard buttons from addon code gets blocked and triggers taint errors.",
    "WOW005": "If SavedVariables are not initialized safely after ADDON_LOADED, settings reset or crash on first login.",
    "WOW006": "Companion scripts with mismatched paths, missing schemas, or broken output silently break the sync pipeline.",
    "WOW007": "WoW Forever secret values cannot be compared or used in math directly; doing so throws an immediate Lua error in combat.",
    "WOW008": "Using removed legacy globals causes nil-call crashes in WoW Forever where those functions were moved to C_ namespaces.",
    "WOW009": "On WoW Forever the combat log never reaches addons: COMBAT_LOG_EVENT_UNFILTERED delivers nothing and CombatLogGetCurrentEventInfo() is not available, so this code gets no data or errors. Use C_DamageMeter or the UNIT_COMBAT event instead.",
    "WOW010": "Checking for Mainline or wrong Classic project IDs makes Forever-only code paths never run or load the wrong branch.",
    "WOW011": "Player names can include or omit realm suffixes; assuming one format causes missing lookups and broken grouping.",
    "WOW012": "A fatal Lua static-analysis error means the code has an invalid construct that will fail at load or runtime.",
    "WOWP001": "WoW runs Lua 5.1, which does not support goto or ::labels::, so a file that uses them fails to compile and never loads.",
    "WOWP002": "Non-ASCII punctuation such as em dashes, en dashes, and curly quotes can turn into garbled characters when files are packaged or shown in game, so plain ASCII punctuation is safer.",
    "WOWP003": "An OnUpdate handler runs on every frame, so polling there uses CPU and can hurt frame rate even when nothing changed. Event-driven updates only run when something actually happens.",
    "WOWP004": "Registering an event that does not exist in this client version raises a Lua error unless guarded.",
    "WOWP005": "Classic tooltip hooks are deprecated in newer clients; TooltipDataProcessor is the reliable replacement.",
    "WOWP006": "Lua 5.1 hard-caps each function or file chunk at 200 local variables; exceeding it fails to compile.",
    "WOWP008": "A UTF-8 BOM at the start of a file can make Lua 5.1 reject it as a syntax error, and non-UTF-8 bytes can show up as garbled text in game.",
    "WOWP009": "Sharing Blizzard's StaticPopup pool can taint default dialogs or collide with other addons.",
    "WOWP010": "Undefined globals, typos, or unused variables often point to silent bugs where a function or variable was misspelled.",
}

MISSING_LIBRARY_WHY = ("A library file listed in the manifest is missing from this folder. Packagers often add "
                      "library folders later, but if the library is still missing when the game loads the addon, it errors.")

PROTECTED_CALLS = [
    "C_AuctionHouse.PlaceBid",
    "C_AuctionHouse.StartCommoditiesPurchase",
    "C_AuctionHouse.PostItem",
    "C_AuctionHouse.PostCommodity",
    "C_AuctionHouse.CancelAuction",
    "C_AuctionHouse.ConfirmPostItem",
    "C_AuctionHouse.ConfirmPostCommodity",
]
HARDWARE_DOC_RE = re.compile(r"hardware|hwevent|user click|own click|player'?s click|real click", re.IGNORECASE)
BLIZZARD_CLICK_RE = re.compile(
    r"(AuctionHouse\w*|BrowseBuyoutButton|BidButton|BuyoutButton|BuyButton|PostButton|CreateAuctionButton|"
    r"StaticPopup\d*Button\d|StaticPopup\d*|ItemBuyoutButton|Commodities\w*Button|Auctions\w*Button)"
    r"(?:\.\w+|\[[^\]]*\])*\s*:\s*Click\s*\("
)
PANEL_CALLS = [
    (re.compile(r"(?<![.\w:])ToggleCharacter\s*\("), "ToggleCharacter()"),
    (re.compile(r"(?<![.\w:])OpenWorldMap\s*\("), "OpenWorldMap()"),
    (re.compile(r"(?<![.\w:])OpenAllBags\s*\("), "OpenAllBags()"),
    (re.compile(r"(?<![.\w:])ShowUIPanel\s*\("), "ShowUIPanel()"),
    (re.compile(r"\bWorldMapFrame\s*:\s*SetMapID\s*\("), "WorldMapFrame:SetMapID()"),
]

INTERFACE_RE = re.compile(r"^##\s*Interface(?:-[\w]+)?\s*:\s*(.+?)\s*$", re.IGNORECASE)
SAVED_VARS_RE = re.compile(r"^##\s*SavedVariables(?:PerCharacter)?\s*:\s*(.+?)\s*$", re.IGNORECASE)
LOAD_SV_FIRST_RE = re.compile(r"^##\s*LoadSavedVariablesFirst\s*:\s*1", re.IGNORECASE)
CONDITION_RE = re.compile(r"\[[^\]]*\]")

SCRIPT_SUFFIXES = {".py", ".ps1", ".sh", ".bat", ".cmd"}
SV_PATH_RE = re.compile(r"SavedVariables", re.IGNORECASE)

REMOVED_GLOBALS = [
    "GetItemInfo", "GetItemInfoInstant", "GetSpellInfo", "GetSpellCooldown", "GetItemCooldown", "UnitAura",
    "GetContainerItemInfo", "IsAddOnLoaded", "GetAddOnMetadata", "SetDesaturation", "GetMouseFocus", "EasyMenu",
    "GetQuestLogTitle", "GetNumQuestLogEntries",
]
REMOVED_GLOBAL_RES = {name: re.compile(r"(?<![.\w:])" + name + r"\s*\(") for name in REMOVED_GLOBALS}
BACKDROP_RE = re.compile(r"(?<![\w])BACKDROP_TOOLTIP_\w*")

SECRET_GUARD_RE = re.compile(r"\bissecretvalue\b|\bcanaccessvalue\b|ShouldAurasBeSecret|\bIsSecret\w*\s*\(|\bIsSecret\b")
SECRET_SOURCE_RES = [
    (re.compile(r"(?<![.\w:])(UnitHealth|UnitHealthMax|UnitPower|UnitPowerMax|GetRaidTargetIndex)\s*\("), "unit value"),
    (re.compile(r"\bC_UnitAuras\.\w+\s*\("), "aura data"),
    (re.compile(r"\bC_TooltipInfo\.\w+\s*\("), "tooltip data"),
]
CHAT_EVENT_RE = re.compile(r"CHAT_MSG_\w+")

COMBAT_LOG_RE = re.compile(
    r'RegisterEvent\s*\(\s*["\']COMBAT_LOG_EVENT_UNFILTERED|(?<![.\w:])CombatLogGetCurrentEventInfo\s*\('
)

FLAVOR_TRAPS = [
    (re.compile(r"WOW_PROJECT_ID\s*==\s*(WOW_PROJECT_MAINLINE\b|1\b)|"
                r"(WOW_PROJECT_MAINLINE\b|\b1)\s*==\s*WOW_PROJECT_ID"), "project"),
    (re.compile(r"\b\w*[iI]nterface\w*\s*>=?\s*100000\b|100000\s*<=?\s*\w*[iI]nterface\w*"), "range"),
    (re.compile(r"(tostring\s*\(\s*\w*[iI]nterface\w*\s*\)|\w*[iI]nterface\w*)\s*:\s*"
                r"(sub\s*\(\s*1\s*,\s*1\s*\)\s*==\s*[\"']1[\"']|match\s*\(\s*[\"']\^1)"), "prefix"),
    (re.compile(r"string\.sub\s*\(\s*(tostring\s*\(\s*)?\w*[iI]nterface\w*\s*\)?\s*,\s*1\s*,\s*1\s*\)\s*==\s*[\"']1[\"']"),
     "prefix"),
]

UNITNAME_REALM_RE = re.compile(r"\blocal\s+(\w+)\s*,\s*(\w+)\s*=\s*UnitName\s*\(")
REALM_KEY_RE = re.compile(r"\[\s*(GetRealmName|GetNormalizedRealmName)\s*\(\s*\)\s*\]")

GOTO_RE = re.compile(r"(?<![.\w:])goto\s+\w+|::\s*\w+\s*::")
ONUPDATE_RE = re.compile(r"SetScript\s*\(\s*[\"']OnUpdate[\"']\s*,\s*(?!nil)")
TOOLTIP_HOOK_RE = re.compile(r"[\"']OnTooltipSetItem[\"']|[\"']OnTooltipSetSpell[\"']")
REGISTER_EVENT_RE = re.compile(r":\s*RegisterEvent\s*\(\s*[\"'](\w+)[\"']")
SAFE_EVENTS = {"ADDON_LOADED", "PLAYER_LOGIN", "PLAYER_ENTERING_WORLD", "PLAYER_LOGOUT", "VARIABLES_LOADED"}
LONG_COMMENT_START_RE = re.compile(r"--\[(=*)\[")
# Each flavor trap needs one of its literal needles on the line, so most lines skip the regexes.
FLAVOR_TRAP_PREFILTERS = [
    (pattern, kind, ("WOW_PROJECT",) if kind == "project" else ("100000",) if kind == "range" else ("sub", "match"))
    for pattern, kind in FLAVOR_TRAPS
]
PANEL_PREFILTERS = [(pattern, label, "SetMapID" if label.startswith("WorldMapFrame") else label[:-2])
                    for pattern, label in PANEL_CALLS]
PROTECTED_CALL_RES = [(call, re.compile(re.escape(call) + r"\s*\("),
                       re.compile(r"\btype\s*\(\s*" + re.escape(call))) for call in PROTECTED_CALLS]
REMOVED_ASSIGN_RES = {name: re.compile(r"(?<![.\w:])" + name + r"\s*=(?!=)\s*(.*)$") for name in REMOVED_GLOBALS}
_ANY_REMOVED_GLOBAL_RE = re.compile("|".join(REMOVED_GLOBALS))
MULTI_ASSIGN_RE = re.compile(r"\s*(?:local\s+)?([\w\s,]+?)\s*=(?!=)\s*(.*)$")
SAFE_ALIAS_RHS_RE = re.compile(r"\bns\.|\bNS\.|\bself\.")
REMOVED_GUARD_RES = {
    name: (re.compile(r"(?<![.\w:])" + name + r"\s*(then|and\b)"),
           re.compile(r"\bif\s+(not\s+)?" + name + r"\b"))
    for name in REMOVED_GLOBALS
}
STATICPOPUP_SHOW_RE = re.compile(r"(?<![.\w:])StaticPopup_Show\s*\(")
LOCAL_DECL_RE = re.compile(r"\s*local\s+(function\s+)?\w")
METHOD_CALL_RE = re.compile(r"\w[.:]\w+\s*\(")
CURSE_PUNCT = {"\u2014": "em dash", "\u2013": "en dash", "\u2018": "curly quote", "\u2019": "curly quote",
               "\u201c": "curly quote", "\u201d": "curly quote"}


# ---------------------------------------------------------------- file helpers

def _iter_files(root: Path):
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        # Never follow symlinks: a link could point at files outside the reviewed project.
        if path.is_symlink():
            continue
        if path.is_file():
            yield path, rel.as_posix()


def _read_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        return b""


def _read(path: Path) -> str:
    """Decode safely: never raises on non-UTF-8 bytes, drops a UTF-8 BOM."""
    data = _read_bytes(path)
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.decode("utf-8", errors="replace")


def _strip_lua_comment(line: str) -> str:
    """Remove a trailing -- comment, ignoring -- inside quoted strings."""
    if "--" not in line:
        return line
    quote = None
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "-" and line[i:i + 2] == "--":
            return line[:i]
        i += 1
    return line


# Per-review cache. review_workspace() turns it on for the duration of one run so the Lua
# sources are read, and comment-stripped, only once instead of once per check. Standalone
# calls to individual check functions leave it off and always read fresh from disk.
_RUN_CACHE: dict | None = None


def lua_sources(root: Path, skip_libs: bool = True) -> dict[str, list[str]]:
    cache = _RUN_CACHE
    key = (str(root), skip_libs)
    if cache is not None and key in cache["sources"]:
        return cache["sources"][key]
    out: dict[str, list[str]] = {}
    for path, rel in _iter_files(root):
        if path.suffix.lower() != ".lua":
            continue
        if skip_libs and any(part.lower() in LIB_DIRS for part in Path(rel).parts[:-1]):
            continue
        out[rel] = _read(path).splitlines()
    if cache is not None:
        cache["sources"][key] = out
    return out


def code_lines(lines: list[str]) -> list[str]:
    """Comment-stripped lines, with long-bracket comments blanked out."""
    cache = _RUN_CACHE
    if cache is not None:
        hit = cache["code"].get(id(lines))
        if hit is not None and hit[0] is lines:
            return hit[1]
    out: list[str] = []
    in_long = False
    for raw in lines:
        if in_long:
            if "]]" in raw:
                in_long = False
                raw = raw.split("]]", 1)[1]
            else:
                out.append("")
                continue
        line = _strip_lua_comment(raw)
        if LONG_COMMENT_START_RE.search(line):
            before, after = LONG_COMMENT_START_RE.split(line, maxsplit=1)[0], ""
            if "]]" not in line.split("--[", 1)[1]:
                in_long = True
            line = before + after
        out.append(line)
    if cache is not None:
        cache["code"][id(lines)] = (lines, out)
    return out


# ---------------------------------------------------------------- manifests

def toc_flavor(path: Path) -> tuple[str, str]:
    stem = path.stem
    for suffix in FLAVOR_SUFFIXES:
        if stem.endswith(suffix):
            return stem[: -len(suffix)], suffix[1:]
    return stem, "base"


def is_lib_toc(root: Path, toc: Path) -> bool:
    return any(part.lower() in LIB_DIRS for part in toc.relative_to(root).parts[:-1])


def find_tocs(root: Path) -> list[Path]:
    """Top-level addon manifests, ignoring embedded library manifests."""
    return [p for p, _ in _iter_files(root) if p.suffix.lower() == ".toc" and not is_lib_toc(root, p)]


def toc_entries(path: Path) -> list[tuple[int, str]]:
    entries: list[tuple[int, str]] = []
    for idx, raw in enumerate(_read(path).splitlines(), start=1):
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith("#"):
            continue
        line = CONDITION_RE.sub("", line).strip()
        if not line:
            continue
        entries.append((idx, line.replace("\\", "/")))
    return entries


def toc_saved_variables(tocs: list[Path]) -> list[str]:
    names: list[str] = []
    for toc in tocs:
        for raw in _read(toc).splitlines():
            m = SAVED_VARS_RE.match(raw.strip())
            if m:
                for name in re.split(r"[,\s]+", m.group(1)):
                    if name and name not in names:
                        names.append(name)
    return names


def toc_interface_values(toc: Path) -> tuple[list[str] | None, int | None]:
    for idx, raw in enumerate(_read(toc).splitlines(), start=1):
        m = INTERFACE_RE.match(raw.strip())
        if m:
            return [v.strip() for v in m.group(1).split(",") if v.strip()], idx
    return None, None


def _resolve_entry(toc: Path, root: Path, entry: str) -> Path | None:
    """Resolve a listed path; return None for parent-relative paths outside the workspace."""
    target = (toc.parent / entry)
    try:
        resolved = target.resolve()
    except OSError:
        return None
    if ".." in Path(entry).parts:
        try:
            resolved.relative_to(root)
        except ValueError:
            return None
    return resolved


def check_manifests(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    tocs = find_tocs(root)
    if not tocs:
        return [Finding("WOW001", "error", ".",
                        "No addon .toc manifest found (library .toc files are ignored).",
                        fix_hint="Add <Name>.toc, or a <Name>_Camelot.toc, <Name>_Forever.toc, or <Name>_Mainline.toc for WoW Forever.")]
    groups: dict[tuple[Path, str], dict[str, Path]] = {}
    for toc in tocs:
        base, flavor = toc_flavor(toc)
        groups.setdefault((toc.parent, base), {})[flavor] = toc

    loads_on_forever = False
    for (folder, base), flavors in sorted(groups.items(), key=lambda kv: str(kv[0])):
        if any(f in FOREVER_FLAVORS for f in flavors):
            loads_on_forever = True
        main = flavors.get("base")
        for other_flavor in ("Camelot", "Forever"):
            other = flavors.get(other_flavor)
            if main is None or other is None:
                continue
            a = [e.lower() for _, e in toc_entries(main)]
            b = [e.lower() for _, e in toc_entries(other)]
            if a != b:
                only_a = [e for e in a if e not in b]
                only_b = [e for e in b if e not in a]
                detail = f"only in {main.name}: {only_a}; only in {other.name}: {only_b}" if (only_a or only_b) \
                    else "same files in a different order"
                findings.append(Finding("WOW001", "error", other.relative_to(root).as_posix(),
                                        f"File lists differ between {main.name} and {other.name} ({detail}).",
                                        fix_hint="Make both manifests list the same files in the same order."))
        for toc in flavors.values():
            rel = toc.relative_to(root).as_posix()
            for idx, entry in toc_entries(toc):
                if not entry.lower().endswith((".lua", ".xml")):
                    continue
                resolved = _resolve_entry(toc, root, entry)
                if resolved is None:
                    continue
                if not resolved.is_file():
                    parts = [part.lower() for part in Path(entry).parts[:-1]]
                    if any(part in LIB_DIRS for part in parts):
                        findings.append(Finding("WOWP008", "warning", rel, line=idx,
                                                message=(f"{toc.name} lists library file {entry}, which is not in this folder "
                                                         "(library folders are often supplied by the packager)."),
                                                why_it_matters=MISSING_LIBRARY_WHY))
                        continue
                    findings.append(Finding("WOW001", "error", rel, line=idx,
                                            message=f"{toc.name} lists {entry}, which does not exist."))
    if not loads_on_forever:
        findings.append(Finding("WOW001", "error", ".",
                                "No top-level manifest loads on WoW Forever (only flavor manifests for other clients were found).",
                                fix_hint="Add <Name>.toc, <Name>_Camelot.toc, <Name>_Forever.toc, or <Name>_Mainline.toc."))
    return findings


def check_interface(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for toc in find_tocs(root):
        _, flavor = toc_flavor(toc)
        if flavor not in FOREVER_FLAVORS:
            continue
        rel = toc.relative_to(root).as_posix()
        values, line_no = toc_interface_values(toc)
        if values is None:
            findings.append(Finding("WOW002", "error", rel, f"{toc.name} has no '## Interface:' line.",
                                    fix_hint="Add '## Interface: 16001'."))
        elif not (set(values) & FOREVER_INTERFACES):
            findings.append(Finding("WOW002", "error", rel, line=line_no,
                                    message=(f"{toc.name} declares Interface {', '.join(values)}; a WoW Forever manifest "
                                             "must include 16001 (or 16002 for Forever test builds)."),
                                    fix_hint="Use '## Interface: 16001' or add 16001 to the comma-separated list."))
    return findings


# ---------------------------------------------------------------- Lua syntax and encoding

def _allow_missing_tools() -> bool:
    return os.environ.get("LANE_CODER_ALLOW_MISSING_TOOLS", "").strip().lower() in ("1", "true", "yes")


def _is_lua51_binary(path: str) -> bool:
    try:
        proc = subprocess.run([path, "-v"], capture_output=True, text=True, timeout=5)
        out = (proc.stdout or "") + (proc.stderr or "")
        return "Lua 5.1" in out
    except (OSError, subprocess.SubprocessError):
        return False


def find_luac() -> str | None:
    env_val = os.environ.get("LUAC51")
    if env_val:
        resolved = env_val if (Path(env_val).is_file() and os.access(env_val, os.X_OK)) else shutil.which(env_val)
        if resolved:
            return resolved
    for name in ("luac5.1", "luac51"):
        cand = shutil.which(name)
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            return cand
    generic = shutil.which("luac")
    if generic and Path(generic).is_file() and os.access(generic, os.X_OK) and _is_lua51_binary(generic):
        return generic
    return None


_LUAC_TMP_PREFIX_RE = re.compile(r".*?(?:/tmp/[^\s:]+/project/|/project/)")
_LUAC_LOCATION_RE = re.compile(r"^(?P<name>.+?):(?P<line>\d+):\s*(?P<msg>.*)$", re.S)


def _luac_arg(rel: str) -> str:
    """Relative path safe to pass to luac5.1 after '--' (a leading dash is prefixed with ./)."""
    return "./" + rel if rel.startswith("-") else rel


def _clean_luac_error(err: str, names: list[str], rel: str) -> str:
    """Rewrite luac5.1 output so it names the project-relative file and never a server temp path.

    luac5.1 shortens long file names with a leading '...', so a plain string replace can miss
    the temp directory. The '<name>:<line>: <message>' shape is parsed and the name is replaced
    with the relative path outright.
    """
    for name in sorted((n for n in names if n), key=len, reverse=True):
        err = err.replace(name, rel)
    err = _LUAC_TMP_PREFIX_RE.sub("", err)
    m = _LUAC_LOCATION_RE.match(err)
    if m and m.group("name") != rel:
        err = f"{rel}:{m.group('line')}: {m.group('msg')}"
    if "/tmp/" in err or "lane-coder-review-" in err or "lane-coder-luac-" in err:
        err = f"{rel}: Lua 5.1 syntax error (details omitted)."
    return err


def _luac_check_file(luac: str, path: Path, rel: str, root: Path | None = None) -> Finding | None:
    """Run luac5.1 -p on one file and return its WOW003 finding, if any.

    luac5.1 runs with the project root as its working directory on the relative path, so its
    messages name project-relative files instead of server temp directories.
    """
    data = _read_bytes(path)
    root = root if root is not None else path.parent
    try:
        cwd_rel = path.relative_to(root).as_posix()
    except ValueError:
        cwd_rel = rel
    target = _luac_arg(cwd_rel)
    cwd = str(root)
    tmpdir = None
    names = [str(path), cwd_rel, target]
    if data.startswith(b"\xef\xbb\xbf"):
        import tempfile
        # Copy the BOM-stripped bytes under the file's own base name in a private temp folder,
        # so luac5.1 reports that base name rather than a random temp path.
        tmpdir = tempfile.mkdtemp(prefix="lane-coder-luac-")
        base = Path(rel).name or "file.lua"
        with open(os.path.join(tmpdir, base), "wb") as fh:
            fh.write(data[3:])
        cwd = tmpdir
        target = _luac_arg(base)
        names += [os.path.join(tmpdir, base), base, target]
    try:
        proc = subprocess.run([luac, "-p", "--", target], capture_output=True, timeout=30, cwd=cwd)
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        if err.startswith(luac + ": "):
            err = err[len(luac) + 2:]
        err = _clean_luac_error(err, names, rel)
        line = None
        m = re.search(re.escape(rel) + r":(\d+):", err)
        if m:
            line = int(m.group(1))
        return Finding("WOW003", "error", rel, f"Lua 5.1 syntax error: {err}", line=line,
                       fix_hint="Fix the Lua syntax so luac5.1 -p compiles the file.",
                       why_it_matters=RULE_WHY["WOW003"])
    return None


def check_lua_syntax(root: Path) -> list[Finding]:
    lua_files = [(p, rel) for p, rel in _iter_files(root) if p.suffix.lower() == ".lua"]
    if not lua_files:
        return []
    luac = find_luac()
    if luac is None:
        severity = "warning" if _allow_missing_tools() else "error"
        return [Finding(
            "WOW003",
            severity,
            ".",
            "luac5.1 not found (checked $LUAC51 and PATH); Lua 5.1 syntax could not be verified.",
            fix_hint="Install lua5.1 (for example 'apt-get install lua5.1' or 'brew install lua@5.1') or set the LUAC51 environment variable. Set LANE_CODER_ALLOW_MISSING_TOOLS=1 only if you explicitly want to downgrade missing tools to a warning locally.",
            why_it_matters=RULE_WHY["WOW003"],
        )]
    if len(lua_files) < 8:
        results = [_luac_check_file(luac, path, rel, root) for path, rel in lua_files]
    else:
        # Each luac5.1 run is a child process, so threads overlap the process startup cost.
        # pool.map keeps the original file order, so findings come out in the same order.
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 1)) as pool:
            results = list(pool.map(lambda item: _luac_check_file(luac, item[0], item[1], root), lua_files))
    return [f for f in results if f is not None]


def _load_wow_read_globals() -> tuple[str, ...]:
    """Blizzard globals from wow_globals.txt next to this file (comments and blanks skipped)."""
    path = Path(__file__).resolve().with_name("wow_globals.txt")
    names: list[str] = []
    seen: set[str] = set()
    for raw in path.read_text(encoding="utf-8").splitlines():
        name = raw.split("#", 1)[0].strip()
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return tuple(names)


WOW_READ_GLOBALS: tuple[str, ...] = _load_wow_read_globals()

_GLOBAL_DEF_RE = re.compile(r"^(?:function\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*(?:=|\()")
_GLOBAL_FUNC_RE = re.compile(r"^\s*function\s+([A-Za-z_][A-Za-z0-9_]*)\s*[.:(]")
_G_DOT_ASSIGN_RE = re.compile(r"(?<![\w.])_G\.([A-Za-z_][A-Za-z0-9_]*)\s*=(?!=)")
_G_KEY_ASSIGN_RE = re.compile(r"""(?<![\w.])_G\[\s*(['"])([A-Za-z_][A-Za-z0-9_]*)\1\s*\]\s*=(?!=)""")
_G_VAR_ASSIGN_RE = re.compile(r"(?<![\w.])_G\[\s*([A-Za-z_][A-Za-z0-9_]*)\s*\]\s*=(?!=)")
_LOCAL_STR_RE = re.compile(r"""\blocal\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(['"])([A-Za-z_][A-Za-z0-9_]*)\2""")
_SLASH_DEF_RE = re.compile(r"(?<![\w.])(SLASH_[A-Za-z0-9_]*?\d+)\s*=(?!=)")
_XML_NAME_RE = re.compile(r"""<(Frame|Button|CheckButton|EditBox|ScrollFrame|ScrollingMessageFrame|Slider|StatusBar|"""
                          r"""GameTooltip|Cooldown|Model|PlayerModel|DressUpModel|TabardModel|MessageFrame|SimpleHTML|"""
                          r"""ColorSelect|MovieFrame|Browser|Font|FontString|Texture|AnimationGroup|Ui)\b([^>]*)>""",
                          re.IGNORECASE | re.DOTALL)
_XML_NAME_ATTR_RE = re.compile(r"""\bname\s*=\s*(['"])([^'"]+)\1""")
_XML_VIRTUAL_RE = re.compile(r"""\bvirtual\s*=\s*(['"])true\1""", re.IGNORECASE)
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_LUA_KEYWORDS = {"if", "for", "while", "repeat", "until", "elseif", "else", "end", "do", "then", "function"}
_LUACHECK_LINE_RE = re.compile(r"^(.+?):(\d+):\d+:\s*\(([EW]\d+)\)\s*(.+)$")


def _extract_addon_globals(root: Path, sources: dict[str, list[str]]) -> list[str]:
    """Globals the addon itself defines: SavedVariables, global assignments and functions,
    _G.Name / _G["Name"] / _G[localString] writes, SLASH_* command names, and XML named objects."""
    names: set[str] = set(toc_saved_variables(find_tocs(root)))
    for lines in sources.values():
        code = code_lines(lines)
        local_strings: dict[str, str] = {}
        for line in code:
            for m in _LOCAL_STR_RE.finditer(line):
                local_strings[m.group(1)] = m.group(3)
        for line in code:
            stripped = line.lstrip()
            if not stripped.startswith("local ") and not stripped.startswith("return "):
                m = _GLOBAL_DEF_RE.match(stripped)
                if m and m.group(1) not in _LUA_KEYWORDS:
                    names.add(m.group(1))
            m = _GLOBAL_FUNC_RE.match(line)
            if m:
                names.add(m.group(1))
            names.update(m.group(1) for m in _G_DOT_ASSIGN_RE.finditer(line))
            names.update(m.group(2) for m in _G_KEY_ASSIGN_RE.finditer(line))
            for m in _G_VAR_ASSIGN_RE.finditer(line):
                if m.group(1) in local_strings:
                    names.add(local_strings[m.group(1)])
            names.update(_SLASH_DEF_RE.findall(line))
    # XML files, including files under embedded library folders, can create named global frames.
    for path, rel in _iter_files(root):
        if path.suffix.lower() != ".xml":
            continue
        text = _read(path)
        for m in _XML_NAME_RE.finditer(text):
            attrs = m.group(2)
            if _XML_VIRTUAL_RE.search(attrs):
                continue
            nm = _XML_NAME_ATTR_RE.search(attrs)
            if nm and "$" not in nm.group(2) and _IDENT_RE.match(nm.group(2)):
                names.add(nm.group(2))
    return sorted(names)


def find_luacheck() -> str | None:
    env_val = os.environ.get("LUACHECK")
    if env_val:
        resolved = env_val if (Path(env_val).is_file() and os.access(env_val, os.X_OK)) else shutil.which(env_val)
        if resolved:
            return resolved
    return shutil.which("luacheck")


def check_luacheck(root: Path) -> list[Finding]:
    sources = lua_sources(root, skip_libs=True)
    if not sources:
        return []
    luacheck = find_luacheck()
    if luacheck is None:
        return [Finding(
            "WOWP010",
            "warning",
            ".",
            "luacheck is not installed; Lua static lint checks (undefined globals, unused variables) were skipped.",
            fix_hint="Install luacheck (for example 'apt-get install lua-check' or 'luarocks install luacheck').",
            why_it_matters=RULE_WHY["WOWP010"],
        )]
    rels = sorted(sources.keys())[:MAX_LUACHECK_FILES]
    addon_globals = _extract_addon_globals(root, sources)
    luac_available = find_luac() is not None

    import tempfile
    cfg_lines = [
        'std = "lua51"',
        'ignore = {"111", "112", "212/self", "212/_", "211/_", "611", "612", "613", "614", "631"}',
        "read_globals = {" + ", ".join(f'"{g}"' for g in WOW_READ_GLOBALS) + "}",
        "globals = {" + ", ".join(f'"{g}"' for g in addon_globals) + "}",
    ]
    tmp_cfg = None
    try:
        fd, tmp_cfg = tempfile.mkstemp(prefix="lane-coder-luacheck-", suffix=".lua")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(cfg_lines) + "\n")
        cmd = [
            luacheck,
            "--no-color",
            "--formatter",
            "plain",
            "--codes",
            "--no-cache",
            # Ignore any default or project luacheck config; only our generated config applies.
            "--no-default-config",
            "--config",
            tmp_cfg,
            # "--" stops luacheck from treating a file name such as "--config=..." as an option.
            "--",
            *rels,
        ]
        try:
            proc = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=30)
        except subprocess.TimeoutExpired:
            return [Finding(
                "WOWP010",
                "warning",
                ".",
                "luacheck timed out after 30 seconds.",
                fix_hint="Run luacheck locally on smaller subfolders.",
                why_it_matters=RULE_WHY["WOWP010"],
            )]
    finally:
        if tmp_cfg and os.path.exists(tmp_cfg):
            os.unlink(tmp_cfg)

    findings: list[Finding] = []
    warnings_added = 0
    truncated_warnings = 0
    for raw in (proc.stdout or "").splitlines():
        m = _LUACHECK_LINE_RE.match(raw.strip())
        if not m:
            continue
        rel, line_str, code, msg = m.group(1), m.group(2), m.group(3), m.group(4).strip()
        line_no = int(line_str)
        if code.startswith("E"):
            # Skip E011 when luac5.1 is already running to avoid duplicate syntax error reports.
            if code == "E011" and luac_available:
                continue
            findings.append(Finding(
                "WOW012",
                "error",
                rel,
                f"luacheck {code}: {msg}",
                line=line_no,
                fix_hint="Fix the fatal Lua error reported by luacheck.",
                why_it_matters=RULE_WHY["WOW012"],
            ))
        else:
            if warnings_added < MAX_LUACHECK_WARNINGS:
                warnings_added += 1
                fix = (
                    "Check for a typo in the variable or function name, declare it as local, or verify it exists in WoW Forever."
                    if code == "W113"
                    else "Clean up the unused variable, shadowing, or lint warning reported by luacheck."
                )
                findings.append(Finding(
                    "WOWP010",
                    "warning",
                    rel,
                    f"luacheck {code}: {msg}",
                    line=line_no,
                    fix_hint=fix,
                    why_it_matters=RULE_WHY["WOWP010"],
                ))
            else:
                truncated_warnings += 1
    if truncated_warnings:
        findings.append(Finding(
            "WOWP010",
            "warning",
            ".",
            f"Plus {truncated_warnings} more luacheck warning(s) omitted to keep the report readable.",
            fix_hint="Run luacheck locally to see the full list.",
            why_it_matters=RULE_WHY["WOWP010"],
        ))
    return findings


def check_encoding(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for path, rel in _iter_files(root):
        if path.suffix.lower() not in {".lua", ".toc", ".xml"}:
            continue
        data = _read_bytes(path)
        if data.startswith(b"\xef\xbb\xbf"):
            findings.append(Finding("WOWP008", "warning", rel, line=1,
                                    message="File starts with a UTF-8 BOM, which Lua 5.1 can reject as a syntax error.",
                                    fix_hint="Save the file as UTF-8 without BOM."))
            data = data[3:]
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            findings.append(Finding("WOWP008", "warning", rel,
                                    message=f"File is not valid UTF-8 (byte {exc.start}); it was read with replacement characters.",
                                    fix_hint="Convert the file to UTF-8."))
    return findings


# ---------------------------------------------------------------- protected actions and taint

def check_protected_apis(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for rel, lines in lua_sources(root).items():
        raw_lines = lines
        code = code_lines(lines)
        file_text = "\n".join(code)
        if not ("C_AuctionHouse" in file_text or "Click" in file_text
                or any(needle in file_text for _, _, needle in PANEL_PREFILTERS)):
            continue  # no line in this file can match a WOW004 pattern
        for idx, line in enumerate(code, start=1):
            # Cheap literal prefilters: every pattern below needs one of these substrings.
            has_ah = "C_AuctionHouse" in line
            has_click = "Click" in line
            panels = [(pattern, label) for pattern, label, needle in PANEL_PREFILTERS if needle in line]
            if not (has_ah or has_click or panels):
                continue
            documented: bool | None = None

            def is_documented() -> bool:
                nonlocal documented
                if documented is None:
                    context = "\n".join(raw_lines[max(0, idx - 3): idx])
                    documented = bool(HARDWARE_DOC_RE.search(context))
                return documented

            if has_ah:
                for call, call_re, type_re in PROTECTED_CALL_RES:
                    if not call_re.search(line):
                        continue
                    if type_re.search(line) or "hooksecurefunc" in line:
                        continue
                    if is_documented():
                        continue
                    findings.append(Finding("WOW004", "error", rel, line=idx,
                                            message=f"Protected #hwevent API call {call}() without a documented hardware-click gate.",
                                            fix_hint="Remove the call, or only run it from the player's own hardware click and document that."))
            m = BLIZZARD_CLICK_RE.search(line) if has_click else None
            if m and not is_documented():
                findings.append(Finding("WOW004", "error", rel, line=idx,
                                        message=f"Scripted :Click() on Blizzard frame {m.group(1)} is protected (#hwevent).",
                                        fix_hint="Remove the :Click() call and let the user click the Blizzard button."))
            for pattern, label in panels:
                if pattern.search(line) and not is_documented():
                    findings.append(Finding("WOW004", "error", rel, line=idx,
                                            message=f"{label} from addon code can taint or be blocked as a protected UI action.",
                                            fix_hint="Let the player open Blizzard panels with Blizzard's own keybinds or buttons."))
    return findings


def _has_secret_guard(text: str) -> bool:
    """Same result as SECRET_GUARD_RE.search(text); every alternative contains one of these literals."""
    if not ("issecretvalue" in text or "canaccessvalue" in text or "ShouldAurasBeSecret" in text
            or "IsSecret" in text):
        return False
    return bool(SECRET_GUARD_RE.search(text))


_FOREVER_PROJECT_RE = re.compile(r"WOW_PROJECT_.*CAMELOT|C_\w*Forever|IS_FOREVER|IsForever", re.IGNORECASE)
_FOREVER_PROJECT_LOWER_RE = re.compile(r"wow_project_.*camelot|c_\w*forever|is_forever|isforever")
# Non-ASCII characters that re.IGNORECASE treats as ASCII I, S, or K.
_CASEFOLD_SPECIALS = ("İ", "ı", "ſ", "K")


def _mentions_forever_project(text: str) -> bool:
    r"""Same result as re.search(r"WOW_PROJECT_.*CAMELOT|C_\w*Forever|IS_FOREVER|IsForever", text, re.IGNORECASE).

    The IGNORECASE pattern is slow on large non-ASCII files, so match on text.lower() instead.
    lower() agrees with IGNORECASE except for a few special characters; those fall back to the
    original pattern.
    """
    if any(ch in text for ch in _CASEFOLD_SPECIALS):
        return bool(_FOREVER_PROJECT_RE.search(text))
    lowered = text.lower()
    if "camelot" not in lowered and "forever" not in lowered:
        return False
    return bool(_FOREVER_PROJECT_LOWER_RE.search(lowered))


def _literal_spans(text: str, literal: str):
    """Yield start indexes of every occurrence of literal in text."""
    start = text.find(literal)
    while start != -1:
        yield start
        start = text.find(literal, start + 1)


def _skip_ws_back(text: str, i: int) -> int:
    """Index of the first non-whitespace char before position i (like a backward \\s*)."""
    while i > 0 and text[i - 1].isspace():
        i -= 1
    return i


def _word_at(text: str, i: int, word: str) -> bool:
    """True when word ends exactly at position i and starts on a word boundary."""
    j = i - len(word)
    if j < 0 or text[j:i] != word:
        return False
    return j == 0 or not (text[j - 1].isalnum() or text[j - 1] == "_")


def _sv_type_guard(text: str, name: str, spans: list[int] | None = None) -> bool:
    """Same result as re.search(r"type\\s*\\(\\s*" + name + r"\\b", text), anchored on name."""
    for i in (_literal_spans(text, name) if spans is None else spans):
        end = i + len(name)
        if end < len(text) and (text[end].isalnum() or text[end] == "_"):
            continue
        j = _skip_ws_back(text, i)
        if j == 0 or text[j - 1] != "(":
            continue
        j = _skip_ws_back(text, j - 1)
        if j >= 4 and text[j - 4:j] == "type":
            return True
    return False


def _sv_field_type_check(text: str, name: str, spans: list[int] | None = None) -> bool:
    """Same result as re.search(r"type\\s*\\(\\s*" + name + r"\\s*[.\\[]", text)."""
    for i in (_literal_spans(text, name) if spans is None else spans):
        k = i + len(name)
        while k < len(text) and text[k].isspace():
            k += 1
        if k >= len(text) or text[k] not in ".[":
            continue
        j = _skip_ws_back(text, i)
        if j == 0 or text[j - 1] != "(":
            continue
        j = _skip_ws_back(text, j - 1)
        if j >= 4 and text[j - 4:j] == "type":
            return True
    return False


_SV_AFTER_RE = re.compile(r"\s*(then|==\s*nil|~=\s*nil)")


def _sv_truthy_guard(text: str, name: str, spans: list[int] | None = None) -> bool:
    """Same result as re.search(r"\\bif\\s+(not\\s+)?" + name + r"\\s*(then|==\\s*nil|~=\\s*nil)", text)."""
    for i in (_literal_spans(text, name) if spans is None else spans):
        j = _skip_ws_back(text, i)
        ok = False
        if j < i and _word_at(text, j, "not"):  # (not\s+)? needs whitespace before the name
            k = _skip_ws_back(text, j - 3)
            ok = k < j - 3 and _word_at(text, k, "if")
        if not ok:
            ok = j < i and _word_at(text, j, "if")
        if ok and _SV_AFTER_RE.match(text, i + len(name)):
            return True
    return False


def _sv_or_default(text: str, name: str, spans: list[int] | None = None) -> bool:
    """Same result as re.search(name + r"\\s*=\\s*" + name + r"\\s+or\\s+", text)."""
    n = len(name)
    for i in (_literal_spans(text, name) if spans is None else spans):
        k = i + n
        while k < len(text) and text[k].isspace():
            k += 1
        if k >= len(text) or text[k] != "=" or text.startswith("==", k):
            continue
        k += 1
        while k < len(text) and text[k].isspace():
            k += 1
        if not text.startswith(name, k):
            continue
        k += n
        ws = k
        while k < len(text) and text[k].isspace():
            k += 1
        if k == ws or not text.startswith("or", k):
            continue
        k += 2
        if k < len(text) and text[k].isspace():
            return True
    return False


def _sv_only_nil_resets(sources: dict[str, list[str]], name: str) -> bool:
    """True when every literal code use of the SavedVariables name is a 'Name = nil' reset."""
    esc = re.escape(name)
    use_re = re.compile(r"(?<![\w.\"'\]])(" + esc + r")\b(?![\"'])")
    nil_re = re.compile(r"(?<![\w.:\]])" + esc + r"\s*=\s*nil\s*;?\s*$")
    seen = False
    for lines in sources.values():
        for line in lines:
            if name not in line:
                continue
            if not use_re.search(line):
                continue  # only string-literal mentions, for example the _G["Name"] key
            if not nil_re.search(line):
                return False
            seen = True
    return seen


def _sv_dynamic_init(sources: dict[str, list[str]], all_code: str, name: str) -> bool:
    """True when the addon reads or creates the SavedVariables table through _G[...] on ADDON_LOADED."""
    if "ADDON_LOADED" not in all_code or "_G[" not in all_code:
        return False
    keys = set()
    const_re = re.compile(r"\b(?:local\s+)?(\w+)\s*=\s*[\"']" + re.escape(name) + r"[\"']")
    for m in const_re.finditer(all_code):
        keys.add(m.group(1))
    if re.search(r"_G\s*\[\s*[\"']" + re.escape(name) + r"[\"']\s*\]", all_code):
        return True
    for key in keys:
        if re.search(r"_G\s*\[\s*" + re.escape(key) + r"\s*\]", all_code):
            return True
    return False


def _sv_referenced(text: str, name: str, spans: list[int] | None = None) -> bool:
    """Same result as re.search(r'(?<![\\w."\\'])' + name + r'\\b(?!["\\'])', text)."""
    n = len(name)
    for i in (_literal_spans(text, name) if spans is None else spans):
        if i > 0 and (text[i - 1].isalnum() or text[i - 1] in "_.\"'"):
            continue
        end = i + n
        if end < len(text):
            c = text[end]
            if c.isalnum() or c in "_\"'":
                continue
        return True
    return False


# ---------------------------------------------------------------- SavedVariables

def check_saved_variables(root: Path) -> list[Finding]:
    tocs = find_tocs(root)
    names = toc_saved_variables(tocs)
    if not names:
        return []
    load_first = any(LOAD_SV_FIRST_RE.match(raw.strip()) for toc in tocs for raw in _read(toc).splitlines())
    sources = {rel: code_lines(lines) for rel, lines in lua_sources(root).items()}
    source_texts = {rel: "\n".join(lines) for rel, lines in sources.items()}
    all_code = "\n".join(source_texts.values())
    findings: list[Finding] = []
    first_rel = next(iter(sources), ".")

    if "ADDON_LOADED" not in all_code and not load_first:
        findings.append(Finding("WOW005", "error", first_rel,
                                f"SavedVariables {', '.join(names)} declared but no ADDON_LOADED handler initializes it.",
                                fix_hint="Initialize SavedVariables inside an ADDON_LOADED handler for this addon."))

    toc_by_name: dict[str, list[Path]] = {}
    for toc in tocs:
        for sv in toc_saved_variables([toc]):
            toc_by_name.setdefault(sv, []).append(toc)

    for name in names:
        esc = re.escape(name)
        type_guard = re.compile(r"type\s*\(\s*" + esc + r"\b")
        truthy_guard = re.compile(r"\bif\s+(not\s+)?" + esc + r"\s*(then|==\s*nil|~=\s*nil)")
        or_default = re.compile(esc + r"\s*=\s*" + esc + r"\s+or\s+")
        framework_init = re.compile(r'["\']' + esc + r'["\']')
        field_type_check = re.compile(r"type\s*\(\s*" + esc + r"\s*[.\[]")
        # Literal-anchored equivalents of the four guard regexes; searching the whole joined
        # source with those regexes costs about a second per SavedVariables name on big repos.
        spans = list(_literal_spans(all_code, name))  # scan the joined source once per name
        checked = bool(_sv_type_guard(all_code, name, spans) or _sv_or_default(all_code, name, spans)
                       or _sv_truthy_guard(all_code, name, spans) or _sv_field_type_check(all_code, name, spans))
        if not checked:
            # A shared framework may initialize the table by name, e.g. Lib.NewDB("MyAddonDB", defaults).
            for rel, lines in sources.items():
                if name not in source_texts[rel]:
                    continue
                if any(framework_init.search(l) and METHOD_CALL_RE.search(l) and not SAVED_VARS_RE.match(l.strip())
                       for l in lines if name in l):
                    checked = True
                    break
        if not checked and not _sv_referenced(all_code, name, spans):
            continue  # only referenced dynamically (for example through _G[svName]), so no static check applies
        if not checked and _sv_only_nil_resets(sources, name) and _sv_dynamic_init(sources, all_code, name):
            continue  # the only literal uses are 'Name = nil' resets and the table is built through _G[...]
        if not checked:
            owner = toc_by_name.get(name, tocs)
            findings.append(Finding("WOW005", "error", owner[0].relative_to(root).as_posix() if owner else first_rel,
                                    f"SavedVariables {name} is never checked with type({name}), '{name} = {name} or {{}}', or 'if not {name}'.",
                                    fix_hint=f"Guard initialization with: if type({name}) ~= 'table' then {name} = {{}} end"))
        assign = re.compile(r"(?<![\w.:\]])" + esc + r"\s*=(?!=)\s*(.*)$")
        for rel, lines in sources.items():
            if name not in source_texts[rel]:
                continue  # no line in this file can mention the name
            for idx, line in enumerate(lines, start=1):
                if name not in line:
                    continue
                m = assign.search(line)
                if not m:
                    continue
                rhs = m.group(1).strip()
                # Only a fresh table literal can wipe saved data; nil resets and rebinding to an existing table are fine.
                if not rhs.startswith("{"):
                    continue
                window = "\n".join(lines[max(0, idx - 3): idx + 1])
                if type_guard.search(window) or truthy_guard.search(window) or or_default.search(line):
                    continue
                # The guard can be the enclosing if header several lines above, for example
                # if type(DB) ~= "table" then ... (nested if/else) ... DB = {} end
                if any(type_guard.search(h) or truthy_guard.search(h)
                       for h in _enclosing_if_headers(lines, idx - 1, stop_at_function=False, max_lines=15)):
                    continue
                # Guarded through a local alias, e.g. local db = Name; if type(db) ~= "table" then Name = {} end
                before = "\n".join(lines[max(0, idx - 8): idx - 1])
                aliases = re.findall(r"\blocal\s+(\w+)\s*=\s*" + esc + r"\s*$", before, re.MULTILINE)
                if any(re.search(r"type\s*\(\s*" + re.escape(a) + r"\s*\)|\bif\s+(not\s+)?" + re.escape(a) + r"\b", window)
                       for a in aliases):
                    continue
                if load_first and field_type_check.search(all_code):
                    continue
                findings.append(Finding("WOW005", "error", rel, line=idx,
                                        message=f"Blind SavedVariables assignment '{line.strip()}' without a type({name}) guard.",
                                        fix_hint=f"Only assign when the saved value is missing, for example: if type({name}) ~= 'table' then {name} = {{}} end"))
    return findings


# ---------------------------------------------------------------- companion scripts

def _script_comment_stripped(line: str, suffix: str) -> str:
    if suffix in {".py", ".sh", ".ps1"}:
        idx = line.find("#")
        if idx >= 0 and line[:idx].count("'") % 2 == 0 and line[:idx].count('"') % 2 == 0:
            return line[:idx]
    return line


def check_companion_pipeline(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for path, rel in _iter_files(root):
        suffix = path.suffix.lower()
        if suffix not in SCRIPT_SUFFIXES:
            continue
        lines = [_script_comment_stripped(l, suffix) for l in _read(path).splitlines()]
        text = "\n".join(lines)
        sv_lines = [i for i, l in enumerate(lines, start=1) if SV_PATH_RE.search(l)]
        if not sv_lines:
            continue
        writes = False
        reason_line = sv_lines[0]
        for i in sv_lines:
            l = lines[i - 1]
            if re.search(r"open\s*\([^)]*['\"][rbt]*[wa+][rbt+]*['\"]", l) or \
                    re.search(r"\.write(_text|_bytes)?\s*\(|Set-Content|Out-File|Add-Content|>\s*[^\s=]", l, re.IGNORECASE):
                writes = True
                reason_line = i
                break
            m = re.match(r"\s*\$?([A-Za-z_]\w*)\s*=\s*(.*)$", l)
            if m and SV_PATH_RE.search(m.group(2)):
                var = re.escape(m.group(1))
                write_via_var = re.search(
                    r"(\b" + var + r"\b\s*\)?\s*\.\s*write(_text|_bytes)?\s*\(|"
                    r"open\s*\(\s*\$?" + var + r"\s*,\s*['\"][rbt]*[wa+]"
                    r"|\$?" + var + r"\s*\.\s*(?-i:Open|Write)|"
                    r"(?-i:Set-Content|Out-File|Add-Content)[^\n]*\$?" + var + r"\b|"
                    r">\s*\$?" + var + r"\b)", text, re.IGNORECASE)
                if write_via_var or (suffix in {".sh", ".ps1", ".bat", ".cmd"} and re.search(
                        r"(cp|copy|mv|move|Copy-Item|Move-Item)\b[^\n]*\$?" + var, text, re.IGNORECASE)):
                    writes = True
                    reason_line = i
                    break
            if re.search(r"(Set-Content|Out-File|Copy-Item|Move-Item)\b", l, re.IGNORECASE) and SV_PATH_RE.search(l):
                writes = True
                reason_line = i
                break
        if writes:
            findings.append(Finding("WOW006", "error", rel, line=reason_line,
                                    message=f"Companion script writes to the SavedVariables folder: {lines[reason_line - 1].strip()}",
                                    fix_hint="Write generated data to a .toc-listed Lua data file such as Data.lua instead of WTF/.../SavedVariables."))
    return findings


# ---------------------------------------------------------------- Midnight 12.1 engine quirks

# ---------------------------------------------------------------- block structure helpers

_LUA_TOKEN_RE = re.compile(
    r'"(?:\\.|[^"\\])*"' r"|'(?:\\.|[^'\\])*'"
    r"|\b(function|if|then|elseif|else|do|repeat|until|end|for|while)\b"
)


def _lua_tokens(line: str) -> list[str]:
    """Block keywords on a comment-stripped line, in order, skipping quoted strings."""
    return [m.group(1) for m in _LUA_TOKEN_RE.finditer(line) if m.group(1)]


def _header_start(code: list[str], h: int, limit: int = 6) -> int:
    """First line of an if/elseif header whose 'then' is on line h (multi-line conditions)."""
    if re.match(r"\s*(if|elseif)\b", code[h]) or re.search(r"(^|[;\s])(if|elseif)\b", code[h]):
        return h
    start = h
    while start > 0 and h - start < limit:
        prev = code[start - 1]
        if not prev.strip() or re.search(r"\b(then|do|end|else)\b\s*$", prev):
            break
        start -= 1
        if re.match(r"\s*(if|elseif)\b", prev):
            break
    return start


def _block_frames_before(code: list[str], idx: int, max_lines: int = 400) -> list[dict]:
    """Open block frames at the start of line idx (0-based), outermost first.

    Each frame: {"kind": "function"|"loop"|"repeat"|"if", "line": opener line, "branch": header
    text of the branch currently open, "branch_kind": "if"|"elseif"|"else"}.
    """
    stack: list[dict] = []
    pending_if: list[int] = []  # indexes into stack of if-frames opened but waiting for 'then'
    start = max(0, idx - max_lines)
    for ln in range(start, idx):
        for kind in _lua_tokens(code[ln]):
            if kind == "function":
                stack.append({"kind": "function", "line": ln})
            elif kind == "if":
                stack.append({"kind": "if", "line": ln, "branch": "", "branch_kind": "if", "start": ln})
                pending_if.append(len(stack) - 1)
            elif kind == "then":
                if pending_if:
                    fi = pending_if.pop()
                    s = _header_start(code, stack[fi]["line"])
                    stack[fi]["branch"] = " ".join(l.strip() for l in code[s: ln + 1])
            elif kind in ("elseif", "else"):
                for frame in reversed(stack):
                    if frame["kind"] == "if":
                        frame["branch_kind"] = kind
                        if kind == "else":
                            frame["branch"] = "else"
                        else:
                            s = _header_start(code, ln)
                            frame["branch"] = " ".join(l.strip() for l in code[s: ln + 1])
                            if "then" not in frame["branch"]:
                                frame["branch"] += " " + " ".join(l.strip() for l in code[ln + 1: ln + 4])
                        break
            elif kind in ("for", "while"):
                stack.append({"kind": "loop", "line": ln, "pending_do": True})
            elif kind == "do":
                if stack and stack[-1]["kind"] == "loop" and stack[-1].get("pending_do"):
                    stack[-1]["pending_do"] = False
                else:
                    stack.append({"kind": "loop", "line": ln})
            elif kind == "repeat":
                stack.append({"kind": "repeat", "line": ln})
            elif kind in ("end", "until"):
                if stack:
                    stack.pop()
                pending_if = [i for i in pending_if if i < len(stack)]
    return stack


def _enclosing_if_headers(code: list[str], idx: int, stop_at_function: bool = True,
                          max_lines: int = 25) -> list[str]:
    """Header text of each if/elseif branch enclosing line idx, innermost first.

    An 'else' branch contributes nothing of its own (its condition is the negation), but outer
    branches are still returned. Stops at the enclosing function when stop_at_function is set.
    """
    out: list[str] = []
    for frame in reversed(_block_frames_before(code, idx)):
        if idx - frame["line"] > max_lines:
            break
        if frame["kind"] == "function":
            if stop_at_function:
                break
            continue
        if frame["kind"] == "if" and frame["branch_kind"] in ("if", "elseif"):
            out.append(frame["branch"])
    return out


def _assigned_target(line: str) -> str | None:
    m = re.match(r"\s*(?:local\s+)?([\w.]+)\s*=(?!=)\s*(.*)$", line)
    return m.group(1) if m else None


def _operated_on(line: str, expr_re: str) -> bool:
    """True when the expression is compared, used in math, length, boolean, or indexing on the same line."""
    # String concatenation ".." and tostring() do not throw on secret values, so they are not listed.
    ops = r"(==|~=|<=|>=|<|>|#|\+|-|\*|/|\band\b|\bor\b|\bnot\b)"
    if re.search(expr_re + r"\s*\)|" + expr_re, line):
        pass
    if re.search(expr_re + r"[^\n]*?\)\s*" + ops, line):
        return True
    if re.search(ops + r"\s*\(?\s*" + expr_re, line):
        return True
    if re.search(r"#\s*\(?\s*" + expr_re, line):
        return True
    if re.search(expr_re + r"[^\n]*?\)\s*\[", line):
        return True
    if re.search(r"\bif\s+\(?\s*" + expr_re, line) or re.search(r"\b(while|elseif)\s+\(?\s*" + expr_re, line):
        return True
    return False


def check_secret_values(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for rel, lines in lua_sources(root).items():
        code = code_lines(lines)
        text = "\n".join(code)
        if _has_secret_guard(text):
            continue
        for idx, line in enumerate(code, start=1):
            if "(" not in line or not ("UnitHealth" in line or "UnitPower" in line or "GetRaidTargetIndex" in line
                                        or "C_UnitAuras" in line or "C_TooltipInfo" in line):
                continue  # every secret source pattern is a call on one of these names
            for pattern, label in SECRET_SOURCE_RES:
                m = pattern.search(line)
                if not m:
                    continue
                expr = re.escape(m.group(0).rstrip("( ").rstrip("(")) + r"\s*\([^()]*"
                direct = _operated_on(line, expr)
                target = _assigned_target(line)
                flows = False
                if target and not direct:
                    tvar = re.escape(target.split(".")[-1])
                    window = "\n".join(code[idx: idx + 4])
                    flows = _operated_on(window, r"(?<![\w.])" + tvar + r"(?![\w(])") and bool(
                        re.search(r"(?<![\w.])" + tvar + r"\b", window))
                if direct or flows:
                    findings.append(Finding("WOW007", "error", rel, line=idx,
                                            message=(f"Unguarded operation on secret-capable {label} ({m.group(0).strip()}); "
                                                     "the file never checks issecretvalue / canaccessvalue."),
                                            fix_hint="Guard with issecretvalue(v) or canaccessvalue(v) before comparing, doing math, or indexing."))
                    break
        # Chat event arguments: inside a CHAT_MSG event branch, operating on arg/message parameters.
        if "CHAT_MSG_" in text:  # no chat event in this file, so nothing to inspect
            for idx, line in enumerate(code, start=1):
                chat_event = CHAT_EVENT_RE.search(line)
                if not chat_event:
                    continue
                if chat_event.group(0).startswith("CHAT_MSG_ADDON"):
                    continue  # addon-to-addon messages are not secret player chat text
                block = code[idx - 1: idx + 8]
                params: list[str] = []
                fm = None
                for back in range(idx - 1, max(-1, idx - 6), -1):
                    fm = re.search(r"function\s*\(([^)]*)\)", code[back])
                    if fm:
                        break
                if fm:
                    params = [p.strip() for p in fm.group(1).split(",") if p.strip() and p.strip() != "self"]
                candidates = [p for p in params if p in {"msg", "message", "text", "arg1"}] or params[1:2]
                for off, bline in enumerate(block):
                    for p in candidates:
                        if _operated_on(bline, r"(?<![\w.])" + re.escape(p) + r"(?![\w(])") and re.search(
                                r"(?<![\w.])" + re.escape(p) + r"\b", bline):
                            findings.append(Finding("WOW007", "error", rel, line=idx + off,
                                                    message=f"Unguarded operation on chat event argument '{p}', which can be a secret value.",
                                                    fix_hint="Check issecretvalue(...) before comparing or matching chat message text."))
                            break
                    else:
                        continue
                    break
    return findings


def _function_body(code: list[str], start: int, max_lines: int = 80) -> str:
    """Text from line start to the end of its function block (approximate, keyword depth)."""
    depth = 0
    out: list[str] = []
    for ln in range(start, min(len(code), start + max_lines)):
        out.append(code[ln])
        for kind in _lua_tokens(code[ln]):
            if kind in ("function", "if", "do", "repeat"):
                depth += 1
            elif kind in ("end", "until"):
                depth -= 1
        if depth <= 0 and ln > start:
            break
        if depth <= 0 and ln == start and "end" in _lua_tokens(code[ln]):
            break
    return "\n".join(out)


def _local_rhs(code: list[str], ident: str) -> list[str]:
    """Definitions of a local name in this file: 'local function ident' bodies or 'local ident = rhs'."""
    out: list[str] = []
    fn = re.compile(r"\blocal\s+function\s+" + re.escape(ident) + r"\s*\(")
    assign = re.compile(r"\blocal\s+" + re.escape(ident) + r"\s*=(?!=)\s*(.*)$")
    for i, line in enumerate(code):
        if ident not in line:
            continue
        if fn.search(line):
            out.append(_function_body(code, i))
            continue
        m = assign.search(line)
        if m:
            rhs = m.group(1)
            out.append(rhs)
            # A conditional alias such as '(C_Spell and C_Spell.X) and _Wrap or X' names a local wrapper.
            for ref in re.findall(r"\b(_\w+)\b", rhs):
                for j, other in enumerate(code):
                    if re.search(r"\blocal\s+function\s+" + re.escape(ref) + r"\s*\(", other):
                        out.append(_function_body(code, j))
    return out


def _wrapper_is_safe(code: list[str], rhs: str, depth: int = 0) -> bool:
    """True when a module field's value is a C_ API, a wrapper around one, or a guarded fallback."""
    if "C_" in rhs:
        return True
    if depth > 2:
        return False
    ident = rhs.strip().rstrip(";").strip()
    if not re.fullmatch(r"\w+", ident):
        return False
    for text in _local_rhs(code, ident):
        if "C_" in text or re.search(r"\btype\s*\(\s*" + re.escape(ident), text):
            return True
        if _wrapper_is_safe(code, text, depth + 1):
            return True
    return False


def _safe_module_wrappers(sources: dict[str, list[str]]) -> set[tuple[str, str]]:
    """(Table, Name) pairs where Table.Name is a project polyfill for removed global Name."""
    safe: set[tuple[str, str]] = set()
    names = "|".join(REMOVED_GLOBALS)
    field_fn = re.compile(r"\bfunction\s+(\w+)[.:](" + names + r")\s*\(")
    field_assign = re.compile(r"(?<![\w.])(\w+)\.(" + names + r")\s*=(?!=)\s*(.*)$")
    for lines in sources.values():
        code = code_lines(lines)
        # local mod = {}; local modName = "MikSBT"; _G[modName] = mod  =>  mod is exported as MikSBT
        exports: dict[str, set[str]] = {}
        consts = {}
        for line in code:
            m = re.match(r"\s*(?:local\s+)?(\w+)\s*=\s*[\"'](\w+)[\"']\s*$", line)
            if m:
                consts[m.group(1)] = m.group(2)
        for line in code:
            m = re.search(r"(?<![\w.])(\w+)\s*=(?!=)\s*(\w+)\s*$", line)
            g = re.search(r"_G\s*\[\s*(?:[\"'](\w+)[\"']|(\w+))\s*\]\s*=\s*(\w+)\s*$", line)
            if g:
                gname = g.group(1) or consts.get(g.group(2))
                if gname:
                    exports.setdefault(g.group(3), set()).add(gname)
            elif m and m.group(1) != m.group(2) and not line.strip().startswith("local"):
                exports.setdefault(m.group(2), set()).add(m.group(1))
        for i, line in enumerate(code):
            m = field_fn.search(line)
            if m:
                table, name = m.group(1), m.group(2)
                body = _function_body(code, i)
                ok = "C_" in body or bool(re.search(r"\btype\s*\(\s*" + name + r"\b", body))
            else:
                m = field_assign.search(line)
                if not m:
                    continue
                table, name, rhs = m.group(1), m.group(2), m.group(3)
                ok = _wrapper_is_safe(code, rhs)
            if ok:
                safe.add((table, name))
                for exported in exports.get(table, ()):
                    safe.add((exported, name))
    return safe


def _module_alias_map(code: list[str], wrappers: set[tuple[str, str]]) -> set[str]:
    """Removed-global names that this file rebinds to a safe project module wrapper."""
    out: set[str] = set()
    if not wrappers:
        return out
    names = "|".join(REMOVED_GLOBALS)
    alias = re.compile(r"(?<![\w.])(" + names + r")\s*=(?!=)\s*(\w+)\.(" + names + r")\b")
    for line in code:
        if "=" not in line:
            continue
        m = alias.search(line)
        if m and m.group(1) == m.group(3) and (m.group(2), m.group(3)) in wrappers:
            out.add(m.group(1))
    return out


def _removed_guard_header(header: str, name: str) -> bool:
    """True when an if/elseif header only runs when the removed global exists."""
    n = re.escape(name)
    if re.search(r"\btype\s*\(\s*" + n + r"\s*\)\s*==\s*[\"']function[\"']", header):
        return True
    if re.search(r"\btype\s*\(\s*" + n + r"\s*\)\s*~=\s*[\"']nil[\"']", header):
        return True
    if re.search(r"[\"']function[\"']\s*==\s*type\s*\(\s*" + n + r"\s*\)", header):
        return True
    m = re.match(r"\s*(?:if|elseif)\s+(.*)\s+then\s*$", header)
    if not m:
        return False
    cond = m.group(1)
    # Truthy test such as 'if GetSpellInfo then' or 'elseif GetSpellInfo and x then', but not 'if not GetSpellInfo'.
    for t in re.finditer(r"(?<![.\w:])" + n + r"\b(?!\s*\()", cond):
        before = cond[: t.start()].rstrip()
        if before.endswith("not") and re.search(r"\bnot$", before):
            continue
        if "type" in cond[max(0, t.start() - 8): t.start()]:
            continue
        if before == "" or before.endswith(("and", "or", "(")):
            return True
    return False


def _alias_map(code: list[str]) -> dict[str, bool]:
    """Map removed global names to True when the file rebinds them to a safe C_ API."""
    safe: dict[str, bool] = {}
    for line in code:
        if "=" not in line or not _ANY_REMOVED_GLOBAL_RE.search(line):
            continue
        multi = None
        multi_done = False
        multi_names = None
        for name in REMOVED_GLOBALS:
            if name not in line:
                continue
            m = REMOVED_ASSIGN_RES[name].search(line)
            if m:
                rhs = m.group(1)
            else:
                if not multi_done:
                    multi = MULTI_ASSIGN_RE.match(line)
                    multi_done = True
                if multi and multi_names is None:
                    multi_names = [x.strip() for x in multi.group(1).split(",")]
                if multi and name in multi_names:
                    rhs = multi.group(2)
                else:
                    continue
            if "C_" in rhs or SAFE_ALIAS_RHS_RE.search(rhs):
                safe[name] = True
            elif name not in safe:
                safe[name] = False
    return safe


def check_removed_globals(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    sources = lua_sources(root)
    wrappers = _safe_module_wrappers(sources)
    for rel, lines in sources.items():
        code = code_lines(lines)
        aliases = _alias_map(code)
        module_aliases = _module_alias_map(code, wrappers)
        for idx, line in enumerate(code, start=1):
            # Every removed-global pattern needs "(", so lines without a call can skip them.
            candidates = REMOVED_GLOBAL_RES.items() if "(" in line else ()
            for name, pattern in candidates:
                if name not in line or not pattern.search(line):
                    continue
                if aliases.get(name) or name in module_aliases:
                    continue
                window = "\n".join(code[max(0, idx - 3): idx])
                guard_then, guard_if = REMOVED_GUARD_RES[name]
                if guard_then.search(window) or guard_if.search(window):
                    continue
                if any(_removed_guard_header(h, name)
                       for h in _enclosing_if_headers(code, idx - 1, stop_at_function=True, max_lines=25)):
                    continue
                findings.append(Finding("WOW008", "error", rel, line=idx,
                                        message=f"Call to removed Classic global {name}(); it is nil on WoW Forever (Midnight 12.1 engine).",
                                        fix_hint=f"Use the C_ replacement (for example C_Item.GetItemInfo, C_Spell.GetSpellInfo, C_AddOns.IsAddOnLoaded) or alias it safely."))
            if "BACKDROP_TOOLTIP_" in line and BACKDROP_RE.search(line):
                findings.append(Finding("WOW008", "error", rel, line=idx,
                                        message="BACKDROP_TOOLTIP_* template tables were removed; use BackdropTemplate.",
                                        fix_hint='Create the frame with "BackdropTemplate" and call SetBackdrop with your own table.'))
    return findings


def _static_restriction_flags(sources: dict[str, list[str]]) -> set[str]:
    """Flag names that are set to literal true once and never changed, e.g. 'local isRestricted = true'.

    Returns both the local name and any table field it is copied to ('mod.isRestricted').
    """
    flags: set[str] = set()
    decl = re.compile(r"^\s*(?:local\s+)?(\w*(?:[Rr]estrict|DISABLED|[Dd]isabled)\w*)\s*=\s*true\s*;?\s*$")
    for lines in sources.values():
        code = code_lines(lines)
        for line in code:
            m = decl.match(line)
            if not m:
                continue
            name = m.group(1)
            assign_re = re.compile(r"(?<![\w.])" + re.escape(name) + r"\s*=(?!=)")
            assigns = [l for src in sources.values() for l in code_lines(src) if assign_re.search(l)]
            if len(assigns) != 1:
                continue  # reassigned somewhere, so not a compile-time constant
            flags.add(name)
            field_re = re.compile(r"(?<![\w.])(\w+)\." + re.escape(name) + r"\s*=\s*(?:" + re.escape(name) + r"|true)\s*;?\s*$")
            for src in sources.values():
                for l in code_lines(src):
                    fm = field_re.search(l)
                    if fm:
                        flags.add(fm.group(1) + "." + name)
    # Also accept a table field assigned literal true directly.
    for lines in sources.values():
        for line in code_lines(lines):
            m = re.match(r"^\s*(\w+)\.(\w*(?:[Rr]estrict|DISABLED|[Dd]isabled)\w*)\s*=\s*true\s*;?\s*$", line)
            if m:
                flags.add(m.group(1) + "." + m.group(2))
    return flags


def _flag_pattern(flags: set[str]) -> str:
    return "(?:" + "|".join(re.escape(f) for f in sorted(flags, key=len, reverse=True)) + ")"


def _returns_when_restricted(code: list[str], flags: set[str]) -> bool:
    """True when the file has 'if <flag> ... then' followed by a return before the block ends."""
    if not flags:
        return False
    fp = _flag_pattern(flags)
    head = re.compile(r"\bif\s+(?:[\w.]+\.)?(?:" + fp + r")\b(?!\s*==\s*false)[^~]*\bthen\b|\bif\s+" + fp + r"\s+then\b")
    for i, line in enumerate(code):
        if not head.search(line):
            continue
        if re.search(r"\bnot\s+(?:[\w.]+\.)?" + fp + r"\b", line):
            continue
        if re.search(r"\bthen\b.*\breturn\b", line):
            return True
        for follow in code[i + 1: i + 6]:
            if re.search(r"\breturn\b", follow):
                return True
            if re.search(r"^\s*(end|else|elseif)\b", follow):
                break
    return False


def _site_guarded_by_restriction(code: list[str], idx: int, flags: set[str], registration_guarded: bool) -> bool:
    """True when a CLEU site cannot run because a static restriction flag disables it."""
    if not flags:
        return False
    fp = _flag_pattern(flags)
    # Inside 'if not <flag> then' (or the else branch of 'if <flag> then').
    for frame in reversed(_block_frames_before(code, idx - 1)):
        if frame["kind"] != "if":
            continue
        branch = frame["branch"]
        if frame["branch_kind"] == "else":
            continue
        if re.search(r"\bnot\s+(?:[\w.]+\.)?" + fp + r"\b", branch):
            return True
    for header in _enclosing_if_headers(code, idx - 1, stop_at_function=False, max_lines=60):
        if re.search(r"\bnot\s+(?:[\w.]+\.)?" + fp + r"\b", header):
            return True
    # Earlier in the same function: 'if <flag> then return end' before this line.
    # Check the enclosing function and any function it is nested in (a closure defined after
    # the early return can never be created when the flag is true).
    stack = _block_frames_before(code, idx - 1)
    starts = [frame["line"] for frame in stack if frame["kind"] == "function"] or [0]
    for fn_start in starts:
        if _returns_when_restricted(code[fn_start: idx - 1], flags):
            return True
    # The site sits in a nested closure inside a guarded registration function, e.g. the
    # 'attempt' callback defined after 'if mod.isRestricted then return end'.
    if registration_guarded and _returns_when_restricted(code, flags):
        return True
    return False


def check_combat_log(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    sources = lua_sources(root)
    flags = _static_restriction_flags(sources)
    codes = {rel: code_lines(lines) for rel, lines in sources.items()}
    registrations: list[tuple[str, int]] = []
    for rel, code in codes.items():
        for idx, line in enumerate(code, start=1):
            if "COMBAT_LOG_EVENT_UNFILTERED" in line and re.search(r'RegisterEvent\s*\(\s*["\']COMBAT_LOG_EVENT_UNFILTERED', line):
                registrations.append((rel, idx))
    guarded_regs = {(rel, idx) for rel, idx in registrations
                    if _site_guarded_by_restriction(codes[rel], idx, flags, False)}
    all_regs_guarded = bool(registrations) and len(guarded_regs) == len(registrations)
    for rel, code in codes.items():
        for idx, line in enumerate(code, start=1):
            if "COMBAT_LOG_EVENT_UNFILTERED" not in line and "CombatLogGetCurrentEventInfo" not in line:
                continue
            m = COMBAT_LOG_RE.search(line)
            if not m:
                continue
            guarded = False
            if flags:
                if (rel, idx) in guarded_regs:
                    guarded = True
                elif "CombatLogGetCurrentEventInfo" in m.group(0):
                    # A handler only runs if the event was registered; if every registration in the
                    # addon is disabled by the restriction flag, or the handler itself checks it,
                    # downgrade to a warning.
                    guarded = all_regs_guarded or _site_guarded_by_restriction(code, idx, flags, False)
                    if not guarded and not registrations:
                        guarded = _site_guarded_by_restriction(code, idx, flags, False)
            if guarded:
                findings.append(Finding("WOW009", "warning", rel, line=idx,
                                        message=f"{m.group(0)} is disabled here by a restriction flag that is always true, so it never runs on WoW Forever.",
                                        fix_hint="Keep the combat log path disabled, or remove it and use C_DamageMeter or the UNIT_COMBAT event instead."))
                continue
            findings.append(Finding("WOW009", "error", rel, line=idx,
                                    message=f"{m.group(0)} is not available to addons on WoW Forever; the combat log never reaches addon code.",
                                    fix_hint="Use C_DamageMeter or the UNIT_COMBAT event instead."))
    return findings


def check_flavor_traps(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for rel, lines in lua_sources(root).items():
        code = code_lines(lines)
        text = "\n".join(code)
        has_interface_range = bool(re.search(r"16001|16002|1[56]0\d\d", text)) or _mentions_forever_project(text)
        for idx, line in enumerate(code, start=1):
            project_line = "WOW_PROJECT" in line
            interface_line = "nterface" in line or "NTERFACE" in line
            if not (project_line or interface_line):
                continue
            for pattern, kind in FLAVOR_TRAPS:
                if kind == "project":
                    if not project_line:
                        continue
                elif not interface_line or (kind == "range" and "100000" not in line) or \
                        (kind == "prefix" and "sub" not in line and "match" not in line):
                    continue
                if not pattern.search(line):
                    continue
                if kind == "project" and has_interface_range:
                    continue
                msg = {
                    "project": "WOW_PROJECT_ID == WOW_PROJECT_MAINLINE (or 1) alone cannot tell WoW Forever apart from retail.",
                    "range": "An interface check of >= 100000 fails on WoW Forever, whose interface is 16001.",
                    "prefix": "A 'starts with 1' interface check also matches Classic Era (11509).",
                }[kind]
                findings.append(Finding("WOW010", "error", rel, line=idx, message=msg,
                                        fix_hint="Detect WoW Forever with select(4, GetBuildInfo()) in the 16001/16002 range, or a Forever-specific API."))
                break
    return findings


def check_name_realm(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for rel, lines in lua_sources(root).items():
        code = code_lines(lines)
        text = "\n".join(code)
        for idx, line in enumerate(code, start=1):
            m = UNITNAME_REALM_RE.search(line) if "UnitName" in line else None
            if m and re.search(r"realm", m.group(2), re.IGNORECASE):
                context = "\n".join(code[max(0, idx - 4): idx + 4])
                if re.search(r"IS_FOREVER|UnitNameParts", context):
                    continue  # guarded for Forever, or the second return is handled as a surname
                findings.append(Finding("WOW011", "error", rel, line=idx,
                                        message=(f"'local {m.group(1)}, {m.group(2)} = UnitName(': on WoW Forever UnitName returns "
                                                 "firstName, surname, not a realm."),
                                        fix_hint="Name the second return 'surname' and get the realm from GetRealmName() / GetNormalizedRealmName() with a fallback."))
            if ("GetRealmName" in line or "GetNormalizedRealmName" in line) and REALM_KEY_RE.search(line):
                window = line
                if re.search(r"\bor\b", window) or re.search(r"GetRealmName\s*\(\s*\)\s*or|GetNormalizedRealmName\s*\(\s*\)\s*or", text):
                    continue
                findings.append(Finding("WOW011", "error", rel, line=idx,
                                        message="Table keyed directly by GetRealmName(), which can return an empty string on live realms.",
                                        fix_hint='Use a fallback key, for example: local realm = GetRealmName(); if not realm or realm == "" then realm = "Unknown" end'))
    return findings


# ---------------------------------------------------------------- advisory policy

def check_advisory(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    sources = lua_sources(root, skip_libs=True)
    addon_text = "\n".join("\n".join(code_lines(v)) for v in sources.values())
    uses_tooltip_processor = "TooltipDataProcessor" in addon_text
    for rel, lines in sources.items():
        code = code_lines(lines)
        parts = [p.lower() for p in Path(rel).parts]
        is_locale = any("locale" in p for p in parts[:-1]) or "locale" in Path(rel).stem.lower()
        raw_text = "\n".join(lines)
        # WOWP001 Lua 5.1 only: no goto / labels.
        for idx, line in enumerate(code, start=1):
            if ("goto" in line or "::" in line) and GOTO_RE.search(line):
                findings.append(Finding("WOWP001", "warning", rel, line=idx,
                                        message="'goto' or a ::label:: is not Lua 5.1 (EllesmereUI CONTRIBUTING: Lua 5.1 only).",
                                        fix_hint="Rewrite with loops, functions, or conditionals."))
        # WOWP002 ASCII only punctuation (skip locale files, which hold translated text).
        if not is_locale:
            for idx, raw in enumerate(lines, start=1):
                hits = [] if raw.isascii() else sorted({label for ch, label in CURSE_PUNCT.items() if ch in raw})
                if hits:
                    findings.append(Finding("WOWP002", "warning", rel, line=idx,
                                            message=f"Non-ASCII punctuation ({', '.join(hits)}); EllesmereUI CONTRIBUTING asks for ASCII only.",
                                            fix_hint="Replace with plain ASCII punctuation such as '-' or straight quotes."))
        # WOWP003 OnUpdate polling.
        onupdate_lines = [idx for idx, line in enumerate(code, start=1) if "OnUpdate" in line and ONUPDATE_RE.search(line)]
        if onupdate_lines:
            findings.append(Finding("WOWP003", "warning", rel, line=onupdate_lines[0],
                                    message=(f"OnUpdate handler set ({len(onupdate_lines)} occurrence(s)); "
                                             "prefer event-driven updates over per-frame polling."),
                                    fix_hint="Drive updates from events or a throttled ticker that stops when idle."))
        # WOWP004 event registration safety.
        file_text = "\n".join(code)
        if "IsEventValid" not in file_text:
            for idx, line in enumerate(code, start=1):
                m = REGISTER_EVENT_RE.search(line) if "RegisterEvent" in line else None
                if not m or m.group(1) in SAFE_EVENTS:
                    continue
                if "pcall" in line:
                    continue
                findings.append(Finding("WOWP004", "warning", rel, line=idx,
                                        message=f"RegisterEvent(\"{m.group(1)}\") without pcall or C_EventUtils.IsEventValid; an unknown event raises a Lua error.",
                                        fix_hint="Wrap registration in pcall(frame.RegisterEvent, frame, event) or check C_EventUtils.IsEventValid(event)."))
                break
        # WOWP005 TooltipDataProcessor over Classic tooltip hooks.
        for idx, line in enumerate(code, start=1):
            if ("OnTooltipSetItem" in line or "OnTooltipSetSpell" in line) and TOOLTIP_HOOK_RE.search(line) and ("HookScript" in line or "hooksecurefunc" in line) and not uses_tooltip_processor:
                findings.append(Finding("WOWP005", "warning", rel, line=idx,
                                        message="Classic OnTooltipSetItem/OnTooltipSetSpell hook; prefer TooltipDataProcessor.AddTooltipPostCall.",
                                        fix_hint="Use TooltipDataProcessor.AddTooltipPostCall(Enum.TooltipDataType.Item, fn)."))
                break
        # WOWP006 Lua 5.1 local variable cap (200 per function).
        locals_in_main = sum(1 for line in code if line.startswith("local") and LOCAL_DECL_RE.match(line))
        if locals_in_main > 180:
            findings.append(Finding("WOWP006", "warning", rel,
                                    message=f"{locals_in_main} top-level local declarations; Lua 5.1 allows at most 200 locals per function.",
                                    fix_hint="Group locals into a namespace table (ns.X) or split the file."))
        # WOWP009 StaticPopup_Show instead of an addon-owned confirm.
        for idx, line in enumerate(code, start=1):
            if "StaticPopup_Show" in line and STATICPOPUP_SHOW_RE.search(line):
                findings.append(Finding("WOWP009", "warning", rel, line=idx,
                                        message="StaticPopup_Show() shares Blizzard's popup pool; an addon-owned confirm dialog avoids taint and collisions.",
                                        fix_hint="Use your addon's own confirmation frame where practical."))
                break
        _ = raw_text
    return findings


def review_workspace(workspace: str | Path) -> ReviewReport:
    global _RUN_CACHE
    previous = _RUN_CACHE
    _RUN_CACHE = {"sources": {}, "code": {}}
    try:
        return _review_workspace_uncached(workspace)
    finally:
        _RUN_CACHE = previous


def _review_workspace_uncached(workspace: str | Path) -> ReviewReport:
    root = Path(workspace).resolve()
    findings: list[Finding] = []
    findings.extend(check_manifests(root))
    findings.extend(check_interface(root))
    findings.extend(check_lua_syntax(root))
    findings.extend(check_protected_apis(root))
    findings.extend(check_saved_variables(root))
    findings.extend(check_companion_pipeline(root))
    findings.extend(check_secret_values(root))
    findings.extend(check_removed_globals(root))
    findings.extend(check_combat_log(root))
    findings.extend(check_flavor_traps(root))
    findings.extend(check_name_realm(root))
    findings.extend(check_encoding(root))
    findings.extend(check_advisory(root))
    findings.extend(check_luacheck(root))
    enriched = [
        f if f.why_it_matters else Finding(
            rule_id=f.rule_id,
            severity=f.severity,
            file=f.file,
            message=f.message,
            line=f.line,
            fix_hint=f.fix_hint,
            why_it_matters=RULE_WHY.get(f.rule_id, ""),
            lane=f.lane,
        )
        for f in findings
    ]
    passed = not any(f.severity == "error" for f in enriched)
    return ReviewReport(
        lane=LANE_NAME,
        workspace=str(root),
        passed=passed,
        findings=enriched,
        checks_run=HARD_RULES + ADVISORY_RULES,
    )
