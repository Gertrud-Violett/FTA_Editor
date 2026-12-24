"""Acceptance tests of what the grid's source must and must not contain.

Rule: "the grid module imports these functions and defines no number parser of its
own". A reader confirms it by reading; these checks catch the usual ways of getting
it wrong (a second reader of cell text, a copy of the parsers) and fail until
``tabs/grid.js`` exists. The last tests keep user folders, e-mail addresses and private words out of the public repository.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
TABS = REPO / "fta_web" / "static" / "js" / "tabs"
GRID = TABS / "grid.js"
GRID_PASTE = TABS / "grid_paste.js"


def strip_comments(source):
    """The source without ``//`` and ``/* */`` comments (string-aware enough for these checks)."""
    out, i, n = [], 0, len(source)
    quote = None
    while i < n:
        c = source[i]
        if quote:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(source[i + 1])
                i += 1
            elif c == quote:
                quote = None
        elif c in "'\"`":
            quote = c
            out.append(c)
        elif source.startswith("//", i):
            while i < n and source[i] != "\n":
                i += 1
            continue
        elif source.startswith("/*", i):
            end = source.find("*/", i + 2)
            i = n if end < 0 else end + 1
        else:
            out.append(c)
        i += 1
    return "".join(out)


def grid_source():
    assert GRID.is_file(), "missing %s (F3 T2)" % GRID
    return strip_comments(GRID.read_text(encoding="utf-8"))


def imported_names(source):
    """``{name: module path}`` for every named import of a JS module."""
    found = {}
    for names, path in re.findall(r"import\s*\{([^}]*)\}\s*from\s*['\"]([^'\"]+)['\"]", source):
        for part in names.split(","):
            part = part.strip()
            if part:
                found[part.split(" as ")[-1].strip()] = path
    return found


def test_grid_js_exists_and_is_a_tab_module():
    source = grid_source()
    assert re.search(r"export\s+const\s+id\s*=\s*'grid'", source)
    assert re.search(r"export\s+const\s+advanced\s*=\s*true", source)
    assert re.search(r"export\s+(async\s+)?function\s+mount\b", source)


def test_grid_js_imports_the_existing_parsers():
    names = imported_names(grid_source())
    assert names.get("parseProbability", "").endswith("dialogs.js"), names
    assert names.get("numberParser", "").endswith("analysis_common.js"), names


def test_grid_js_calls_the_parser_of_each_numeric_column():
    source = grid_source()
    assert len(re.findall(r"\bparseProbability\s*\(", source)) >= 1
    # lambda and mu: numberParser(0); T and tau: numberParser(0, { exclusive: true })
    assert len(re.findall(r"\bnumberParser\s*\(\s*0\s*\)", source)) >= 1
    assert len(re.findall(r"\bnumberParser\s*\(\s*0\s*,\s*\{\s*exclusive\s*:\s*true", source)) >= 1


def test_number_parser_is_exported_by_analysis_common_and_still_used_by_quant():
    common = (TABS / "analysis_common.js").read_text(encoding="utf-8")
    assert re.search(r"export\s+function\s+numberParser\s*\(", common), "numberParser must move to analysis_common.js"
    quant = strip_comments((TABS / "quant.js").read_text(encoding="utf-8"))
    assert re.search(r"\bnumberParser\s*\(\s*0\s*,\s*\{\s*exclusive\s*:\s*true", quant)
    assert "parseNumber" in common


@pytest.mark.parametrize("path", [GRID, GRID_PASTE], ids=["grid.js", "grid_paste.js"])
def test_the_grid_modules_define_no_number_parser(path):
    assert path.is_file(), "missing %s (F3)" % path
    source = strip_comments(path.read_text(encoding="utf-8"))
    # no direct reading of text as a number
    assert not re.search(r"\bparseFloat\b|\bparseInt\b|Number\.parse(Float|Int)", source)
    # no pattern that recognises a number: \d, [0-9], a decimal-comma or exponent shape
    assert not re.search(r"\\d|\[0-9\]|\[\+-\]|\[-\+\]|e\[\+-\]", source), "a number pattern in " + path.name
    # no Number(...) / unary plus of something that is cell text
    for call in re.finditer(r"\bNumber\(", source):
        depth, j = 1, call.end()
        while j < len(source) and depth:
            depth += source[j] == "("
            depth -= source[j] == ")"
            j += 1
        argument = source[call.end():j - 1]
        assert not re.fullmatch(r"\s*(?:\w*(?:text|raw|typed|cell|clip)\w*|[\w.]*\.value|str)\s*", argument, re.I), \
            "Number(%s) reads cell text" % argument
    # no function named like a number reader
    names = re.findall(r"function\s+([A-Za-z_$][\w$]*)", source)
    assert not [n for n in names if re.match(r"(parse|read|to)(Number|Num|Float|Prob|Probability|Decimal|Value|Rate)", n, re.I)
                and n != "parseProbability"], names
    assert "function parseProbability" not in source and "function parseNumber" not in source
    assert "function numberParser" not in source


def test_grid_paste_is_pure():
    assert GRID_PASTE.is_file(), "missing %s (F3)" % GRID_PASTE
    source = strip_comments(GRID_PASTE.read_text(encoding="utf-8"))
    assert not re.search(r"\bdocument\b|\bwindow\b|\blocalStorage\b|\bfetch\s*\(", source), "grid_paste.js must have no DOM"
    assert not re.search(r"import[^;]*dialogs\.js|import[^;]*numfmt\.js|import[^;]*analysis_common\.js", source)
    assert re.search(r"export\s+function\s+parseClipboard\b", source)
    assert re.search(r"export\s+function\s+planPaste\b", source)


def test_every_keydown_handler_of_grid_js_starts_with_the_ime_guard():
    source = grid_source()
    handlers = [m.start() for m in re.finditer(r"addEventListener\(\s*'keydown'", source)]
    assert handlers, "the grid has keyboard handling"
    assert source.count("isComposing") >= len(handlers) and "229" in source


# ---------------------------------------------------------------------------
# privacy: the repository is public
# ---------------------------------------------------------------------------

_USER_FOLDER = re.compile(
    r"[A-Za-z]:[\\/]+Users[\\/]+(?!Public\b|Default\b)[A-Za-z0-9._-]{2,}"
    r"|/home/[a-z][a-z0-9._-]+/|/Users/[A-Za-z][A-Za-z0-9._-]+/")
_EMAIL = re.compile(
    r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]*[A-Za-z][A-Za-z0-9-]*)+)")
_EMAIL_DOMAINS_OK = ("example", "example.com", "example.org", "openai.com")
_WORDS_ENV = "FTA_PRIVATE_WORDS_FILE"


def _extra_words():
    """Private words, one per line, from the file named by the environment variable."""
    name = os.environ.get(_WORDS_ENV, "")
    if not name:
        return None
    lines = Path(name).read_text(encoding="utf-8").splitlines()
    return [w.strip() for w in lines if w.strip() and not w.lstrip().startswith("#")]


def _general_hits(text):
    hits = [m.group(0) for m in _USER_FOLDER.finditer(text)]
    for m in _EMAIL.finditer(text):
        domain = m.group(1).lower()
        if not any(domain == ok or domain.endswith("." + ok) for ok in _EMAIL_DOMAINS_OK):
            hits.append(m.group(0))
    return hits


def _not_ignored(names):
    """``names`` without what ``.gitignore`` excludes. A file that is tracked
    locally but excluded there is not part of what is published."""
    if not names:
        return names
    out = subprocess.run(["git", "check-ignore", "--no-index", "-z", "--stdin"],
                         input=b"\0".join(n.encode("utf-8") for n in names) + b"\0",
                         cwd=str(REPO), capture_output=True)
    assert out.returncode in (0, 1), out.stderr
    ignored = {n.decode("utf-8", "replace") for n in out.stdout.split(b"\0") if n}
    return [n for n in names if n not in ignored]


def _listed_files(*listing_args):
    out = subprocess.run(["git", "ls-files", "-z", "--exclude-standard", *listing_args],
                         cwd=str(REPO), capture_output=True)
    assert out.returncode == 0, out.stderr
    names = _not_ignored([n.decode("utf-8", "replace") for n in out.stdout.split(b"\0") if n])
    # A new file counts only inside a folder the repository already tracks, so a local
    # work folder that nothing in the repository mentions is not scanned.
    tracked = subprocess.run(["git", "ls-files", "-z", "--cached"], cwd=str(REPO),
                             capture_output=True).stdout.split(b"\0")
    tops = {n.split("/")[0] for n in _not_ignored(
        [n.decode("utf-8", "replace") for n in tracked if n])}
    return [n for n in names if "/" not in n or n.split("/")[0] in tops]


def _offenders(names, words=None):
    found = []
    pattern = re.compile("|".join(re.escape(w) for w in words), re.IGNORECASE) if words else None
    for rel in names:
        try:
            text = (REPO / rel).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if (pattern.search(text) if pattern else _general_hits(text)):
            found.append(rel)
    return found


def test_no_user_folder_or_email_address_in_a_tracked_file():
    assert _offenders(_listed_files("--cached")) == []


def test_no_user_folder_or_email_address_in_a_new_untracked_file():
    assert _offenders(_listed_files("--others")) == []


def test_no_private_word_in_any_file():
    words = _extra_words()
    if words is None:
        pytest.skip(_WORDS_ENV + " is not set: no private word list to check")
    assert _offenders(_listed_files("--cached", "--others"), words) == []
