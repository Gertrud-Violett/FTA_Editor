"""
Back-to-back (B2B) numeric comparison: the corpus in ``fta_web/tests/b2b/``
through every independent path, compared key by key.

Fast by default (the engine, the create_app() test client, the CLI as a
subprocess, the truth-table oracle, the vendored and the frozen desktop
cores). The large random trees, the real server, the packaged exe and a
second Python build run only with ``FTA_B2B_FULL=1`` (exe checks also need
the exe; see ``b2b_lib.exe_path``). ``fta_web/tests/b2b/run_b2b.py`` runs
everything and prints the comparison matrix.

What each path is compared on, and every intended divergence, is listed in
``fta_web/tests/b2b/README.md``.
"""
import copy
import errno
import json
import os
import shutil
import sys
import time
import urllib.error
from pathlib import Path

import pytest

from fta_web.tests.b2b import b2b_lib as B

pytest.importorskip("flask")

FULL = os.environ.get("FTA_B2B_FULL") == "1"
full_only = pytest.mark.skipif(not FULL, reason="set FTA_B2B_FULL=1 (large trees, servers, exe)")
EXE = B.exe_path()
needs_exe = pytest.mark.skipif(EXE is None, reason="packaged fta_editor.exe not found")

FAST = B.corpus_names(large=False)
LARGE = [n for n in B.corpus_names() if n not in FAST]
NAMES = FAST + (LARGE if FULL else [])
EXPECTED = B.load_expected()
LEGACY = [n for n in NAMES if B.is_legacy(n)]
V17 = [n for n in NAMES if not B.is_legacy(n)]

#: What the frozen desktop core may differ by (fta_web/core/DIVERGENCE.md,
#: plus the 1.7.1 OR-UNION change), and what some trees must show.
DESKTOP_ALLOWED = {"D8", "D14", "D15", "D16", "D17", B.OR_LOG}
DESKTOP_MUST = {"L05_link_cycle.json": {"D17"}, "L07_eta_mode.json": {"D14"},
                "L08_prob_span.json": {"D14"}, "L10_duplicate_ids.json": {"D15"},
                "L12_top_not_root.json": {"D16"}, "L13_minified.json": {"D8"},
                "L16_tiny_or.json": {"D14", B.OR_LOG}}


def assert_rows(rows):
    """Mismatches fail; a documented divergence (``divergence``) does not."""
    bad = [r for r in rows if r.status in ("mismatch", "error")]
    assert not bad, "\n".join(
        "%s %s %s: %s (n=%d, max abs %.3g, max rel %.3g) %s %s" % (
            r.tree, r.path, r.metric, r.status, r.n, r.max_abs, r.max_rel, r.note, r.diffs[:4])
        for r in bad)


@pytest.fixture(scope="module")
def refs():
    return {name: B.run_engine(B.corpus_path(name)) for name in NAMES}


@pytest.fixture(scope="module")
def root(tmp_path_factory):
    """A writable copy of the corpus (open/save-as run against it)."""
    return B.copy_corpus(tmp_path_factory.mktemp("b2b") / "root", B.corpus_names())


# ---- the engine against hand-computed values and a truth-table oracle -----------------------


def test_corpus_is_what_make_corpus_writes(tmp_path):
    """The committed JSON files are exactly the generator's output."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("b2b_make_corpus", B.HERE / "make_corpus.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.HERE = tmp_path
    module.FILES.clear()
    module.EXPECTED.clear()
    module.main()
    for path in sorted(tmp_path.glob("*.json")):
        if path.name == "expected.json":
            continue
        assert path.read_bytes() == (B.HERE / path.name).read_bytes(), path.name
    assert len(list(tmp_path.glob("*.json"))) == len(B.corpus_names()) + 1
    # The hand-computed answers go through math.exp/expm1/log1p, whose last
    # bit depends on the Python build's libm: equal to 1e-14, same keys.
    fresh = json.loads((tmp_path / "expected.json").read_text(encoding="utf-8"))
    kept = B.load_expected()

    def flat(value, prefix=""):
        if isinstance(value, dict):
            out = {}
            for key, item in value.items():
                out.update(flat(item, "%s/%s" % (prefix, key)))
            return out
        return {prefix: value}

    row = B.compare("expected.json", "make_corpus", "values", flat(kept), flat(fresh),
                    rel=1e-14, keys="both")
    assert row.status == "match", row.diffs


def test_corpus_size_and_coverage():
    assert len(B.corpus_names()) >= 25
    assert len(LEGACY) >= 10 and len(V17) >= 15
    assert len([n for n in B.corpus_names() if n.startswith("R")]) >= 3


@pytest.mark.parametrize("name", sorted(n for n in EXPECTED if n in NAMES))
def test_hand_computed_values(refs, name):
    rows = B.check_expected(name, refs[name], EXPECTED[name])
    if "mc_means" in EXPECTED[name]:  # analytical lognormal means
        rows += [r for r in B.check_mc(name, refs[name], EXPECTED[name])
                 if r.metric.startswith("mean~analytical")]
    assert rows
    assert_rows(rows)


@pytest.mark.parametrize("name", NAMES)
def test_oracle_and_engine_invariants(refs, name):
    """Exact probability and minimal cut sets by truth table (<= 16 events,
    no PAND, no cycles); Monte Carlo = point estimate without uncertainty;
    lognormal means vs the analytical ones; summary = cut sets."""
    ref = refs[name]
    rows = (B.check_oracle(name, ref) + B.check_mc(name, ref, EXPECTED.get(name))
            + B.check_engine_internal(name, ref))
    assert_rows(rows)


def test_the_oracle_covers_enough_trees(refs):
    covered = [n for n in FAST if B.check_oracle(n, refs[n])]
    assert len(covered) >= 25, covered


# ---- the HTTP API (create_app() test client) -------------------------------------------------


@pytest.fixture(scope="module")
def api(refs, root):
    transport = B.ClientTransport(root)
    try:
        return {name: B.run_api(transport, root, name, refs[name],
                                per_node_limit=300 if name in LARGE else None)
                for name in NAMES}
    finally:
        transport.close()


@pytest.mark.parametrize("name", NAMES)
def test_api_matches_engine(refs, api, name):
    """Open, /state, /nodes/<id>, summary, cutsets, importance, uncertainty
    (seeded), validate, DOT labels at 6 s.f., XLSX, XML, JSON export,
    DOCX report at 6 s.f., save-as and reopen."""
    rows = B.api_rows(name, refs[name], api[name], "api:client")
    assert len(rows) >= 20 or refs[name]["meta"]["mode"] == "ETA"
    assert_rows(B.relabel_timing(rows, refs[name], api[name]))


def test_overrides_agree_across_engine_api_and_cli(root):
    """A changed mission time (settings / --mission-time) and one-run cut-set
    limits (the Cut Sets tab's body / --max-order --max-count --cutoff)."""
    transport = B.ClientTransport(root)
    try:
        rows = B.override_rows(list(B.OVERRIDE_TREES), transport, root, "overrides")
    finally:
        transport.close()
    assert len(rows) == 6 * len(B.OVERRIDE_TREES)
    assert_rows(rows)


# ---- the CLI (subprocess) ----------------------------------------------------------------------


@pytest.fixture(scope="module")
def cli():
    files = [B.corpus_path(n) for n in NAMES]
    outputs = {}
    for command in B.CLI_COMMANDS:
        code, payload, err = B.run_cli_batch(command, files)
        # ETA files make the FTA-only commands exit 1; validation errors too.
        assert code in (0, 1), (command, code, err)
        outputs[command] = payload
    return B.cli_results(outputs)


@pytest.mark.parametrize("name", NAMES)
def test_cli_matches_engine(refs, cli, name):
    rows = B.cli_rows(name, refs[name], cli.get(name, {}), "cli")
    assert rows
    assert_rows(B.relabel_timing(rows, refs[name], cli.get(name, {})))


@pytest.mark.parametrize("name", ["F14_mixed_plant.json", "T02_2oo3_expanded.json",
                                  "L16_tiny_or.json"])
def test_cli_csv_spot_check(refs, name):
    """--csv carries full precision (str(float)): parse it back exactly."""
    assert_rows(B.cli_csv_rows(name, refs[name]))


# ---- the 1.6 engines ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", LEGACY)
def test_vendored_16_core_matches_except_or_log(name):
    a = B.vendored_attribution(name)
    assert a.ok, a.detail
    assert set(a.divergences) <= {B.OR_LOG}, a.detail


@pytest.mark.parametrize("name", LEGACY)
def test_desktop_core_differences_are_all_documented(name):
    a = B.desktop_attribution(name)
    assert a.ok, a.detail
    assert set(a.divergences) <= DESKTOP_ALLOWED, a.divergences
    assert DESKTOP_MUST.get(name, set()) <= set(a.divergences), (a.divergences, a.detail)


@pytest.mark.parametrize("name", [n for n in V17 if n in FAST])
def test_17_files_in_the_desktop_core_behave_as_documented(name, tmp_path):
    ok, findings = B.desktop_compat(name, tmp_path)
    assert ok, findings


# ---- round trips ---------------------------------------------------------------------------------


@pytest.mark.parametrize("name", NAMES)
def test_engine_save_reopen_is_stable(refs, name, tmp_path):
    core = B.load_web(B.corpus_path(name))
    path = tmp_path / name
    ok, err = core.save_to_json(str(path))
    assert ok, err
    again = B.reload_json_bytes(path.read_bytes())
    ref = refs[name]
    rows = [B.compare(name, "roundtrip", m, ref[m], again[m], keys="both")
            for m in ("calc", "prob", "keys", "analysis")]
    assert_rows(rows)
    assert again["loadWarnings"]["kinds"] == ()  # the saved file needs no repair


# ---- determinism -------------------------------------------------------------------------------------

_HASHSEED_CHILD = r'''
import copy, json, sys
sys.path[:0] = [%(repo)r, %(core)r]
from fta_web import engine, cutsets, importance, uncertainty, lint
out = {}
for path in %(files)r:
    core = engine.WebCore(); core.load_from_json(path)
    tree, analysis = core.get_data(), core.analysis
    r = {"calc": [n.get("calculatedProbability") for n in core._walk(tree)],
         "lint": lint.run(tree, analysis)}
    if core.mode != "ETA":
        r["summary"] = engine.summary(copy.deepcopy(tree), analysis)
        r["cutsets"] = cutsets.compute(copy.deepcopy(tree), analysis)
        r["importance"] = importance.compute(r["cutsets"])
        r["mc"] = uncertainty.run(copy.deepcopy(tree), analysis, n=300, seed=7)
    out[path] = r
def strip(v):
    if isinstance(v, dict):
        return {k: strip(x) for k, x in v.items() if k != "elapsedMs"}
    if isinstance(v, list):
        return [strip(x) for x in v]
    return v
sys.stdout.write(json.dumps(strip(out), sort_keys=True))
'''


def test_results_do_not_depend_on_the_hash_seed():
    """Two processes with different PYTHONHASHSEED (string hashing, hence
    set/dict-of-str iteration order) must give bit-identical results."""
    import subprocess

    files = [str(B.corpus_path(n)) for n in FAST
             if n.startswith(("F14", "L04", "L05", "L10", "O04", "T02", "F12", "F16"))]
    code = _HASHSEED_CHILD % {"repo": str(B.REPO), "core": str(B.CORE_DIR), "files": files}
    outputs = []
    for seed in ("0", "4242"):
        env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONUTF8="1")
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, env=env,
                              timeout=600)
        assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")[-2000:]
        outputs.append(proc.stdout)
    assert outputs[0] == outputs[1]
    assert len(json.loads(outputs[0])) == len(files) == 8


# ---- formatted output parity with the browser ------------------------------------------------------


def test_python_and_browser_formatters_agree_on_every_corpus_number(refs):
    if not B.node_available():
        pytest.skip("node is not installed")
    rows = B.numfmt_rows(list(refs.values()))
    assert_rows(rows)


# ---- the harness: a request the OS could not give a local port ------------------------------------
#
# Flask's server speaks HTTP/1.0, so every request of a server path is its own
# connection, and a closed connection keeps its local port for two minutes on
# Windows (TIME_WAIT). A full run asks about 2,500 times per server path; on a
# machine already short of ports connect() then fails with WinError 10048
# (Tcpip event 4227 in the System log) and the run died with a traceback.


class _Reply:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return b"{}"


def _transport(monkeypatch, wait=0.5, step=0.001):
    """A ServerTransport without a server: only ``_request`` is under test."""
    transport = B.ServerTransport.__new__(B.ServerTransport)
    transport.base, transport.token = "http://127.0.0.1:9", "token"
    monkeypatch.setattr(B.ServerTransport, "PORT_WAIT_SECONDS", wait, raising=False)
    monkeypatch.setattr(B.ServerTransport, "PORT_WAIT_STEP", step, raising=False)
    return transport


def _no_local_port(code=errno.EADDRINUSE):
    """What urlopen raises when connect() gets no local port (10048 on Windows)."""
    return urllib.error.URLError(OSError(code, "Only one usage of each socket address"))


@pytest.mark.parametrize("code", [errno.EADDRINUSE, errno.EADDRNOTAVAIL, errno.ENOBUFS])
def test_server_transport_waits_out_a_shortage_of_local_ports(monkeypatch, capsys, code):
    calls = []

    def urlopen(req, timeout=None):
        calls.append((req.get_method(), req.full_url, req.data))
        if len(calls) <= 3:
            raise _no_local_port(code)
        return _Reply()

    monkeypatch.setattr(B.urllib.request, "urlopen", urlopen)

    assert _transport(monkeypatch).post("/api/file/open", {"path": "x"}) == (200, b"{}")
    # Nothing reached the server on a failed connect, so the same request is sent again.
    assert len(calls) == 4 and len(set(calls)) == 1
    assert calls[0][:2] == ("POST", "http://127.0.0.1:9/api/file/open")
    notice = capsys.readouterr().err
    assert notice.count("local TCP port") == 1, "one notice per wait, not one per attempt"


def test_server_transport_gives_up_on_a_lasting_shortage_and_says_why(monkeypatch):
    def urlopen(req, timeout=None):
        raise _no_local_port()

    monkeypatch.setattr(B.urllib.request, "urlopen", urlopen)
    started = time.monotonic()

    with pytest.raises(RuntimeError, match="no local TCP port") as caught:
        _transport(monkeypatch, wait=0.05).get("/api/state")

    assert time.monotonic() - started >= 0.05
    assert "dynamicport" in str(caught.value), "the message says where to look"
    assert isinstance(caught.value.__cause__, urllib.error.URLError)


def test_server_transport_does_not_retry_any_other_failure(monkeypatch):
    calls = []

    def urlopen(req, timeout=None):
        calls.append(req.full_url)
        raise urllib.error.URLError(ConnectionRefusedError(errno.ECONNREFUSED, "refused"))

    monkeypatch.setattr(B.urllib.request, "urlopen", urlopen)

    with pytest.raises(urllib.error.URLError):
        _transport(monkeypatch).get("/api/state")
    assert len(calls) == 1


# ---- the full run: real servers, the packaged exe, a second Python build ----------------------------


@full_only
def test_real_server_matches_engine(refs, root):
    server = B.ServerTransport(B.source_server_command(), root)
    try:
        rows = []
        for name in NAMES:
            got = B.run_api(server, root, name, refs[name],
                            per_node_limit=300 if name in LARGE else None)
            rows += B.relabel_timing(B.api_rows(name, refs[name], got, "api:server"),
                                     refs[name], got)
    finally:
        server.close()
    assert_rows(rows)


@pytest.fixture(scope="module")
def or_trees():
    """Trees whose numbers this branch's OR fix changed relative to the
    release the exe was built from."""
    return B.or_affected(NAMES)


@full_only
@needs_exe
def test_exe_cli_matches_engine(refs, or_trees):
    """The exe is the 1.7.0 release under CPython 3.14: it may differ from
    this branch by LIBM (last ulp) and the branch's fixes (FIXED:*) only.
    run_b2b.py also proves it bit-identical to its own source."""
    files = [B.corpus_path(n) for n in NAMES]
    outputs = {}
    for command in B.CLI_COMMANDS:
        code, payload, err = B.run_cli_batch(command, files, exe=EXE)
        assert code in (0, 1), (command, code, err)
        outputs[command] = payload
    got = B.cli_results(outputs)
    rows = []
    for name in NAMES:
        mine = got.get(name, {})
        exact = B.cli_rows(name, refs[name], mine, "exe:cli")
        loose = B.cli_rows(name, refs[name], mine, "exe:cli", rel=B.LIBM_REL)
        rows += B.classify_release(
            B.relabel_timing(B.cross_build(exact, loose), refs[name], mine), or_trees, refs[name])
    assert_rows(rows)


@full_only
@needs_exe
def test_exe_server_matches_engine(refs, root, or_trees):
    subset = [n for n in NAMES if n[0] in "FTL"][:20]
    server = B.ServerTransport([str(EXE)], root)
    try:
        rows = []
        for name in subset:
            got = B.run_api(server, root, name, refs[name])
            exact = B.api_rows(name, refs[name], got, "exe:server")
            loose = B.api_rows(name, refs[name], got, "exe:server", rel=B.LIBM_REL)
            rows += B.classify_release(
                B.relabel_timing(B.cross_build(exact, loose), refs[name], got), or_trees, refs[name])
    finally:
        server.close()
    assert_rows(rows)


def _classified(ref, metric, diffs):
    row = B.Row("X.json", "exe:server", metric, "mismatch")
    row.diffs = diffs
    return B.classify_release([row], set(), ref)[0]


def _headline_ref(method="mcub"):
    return {"order": {"ids": ["top"]}, "calc": {"top": 0.069},
            "summary": {"headlineMethod": method}}


def test_the_release_xml_may_differ_only_in_a_top_event_that_holds_the_tree_walk():
    top = ("0000/calc", 0.133239, 0.069)
    row = _classified(_headline_ref(), "xml", [top])
    assert (row.status, row.note) == ("divergence", B.FIX_XML_TOP)
    wrong_value = ("0000/calc", 0.133239, 0.07)
    other_node = ("0001/calc", 0.5, 0.4)
    assert _classified(_headline_ref(), "xml", [wrong_value]).status == "mismatch"
    assert _classified(_headline_ref(), "xml", [top, other_node]).status == "mismatch"
    assert _classified(_headline_ref("treeWalk"), "xml", [top]).status == "mismatch"
    assert _classified(_headline_ref(), "dot", [top]).status == "mismatch"
    assert _classified(None, "xml", [top]).status == "mismatch"


def test_the_release_report_may_print_zero_totals_only_for_an_emptied_cut_set_list():
    zeros = [("cs/mcub", "<missing>", "0"), ("cs/rare", "<missing>", "0")]
    row = _classified({"cutsets": {"truncated": True, "total": 0}}, "docx@6sf", zeros)
    assert (row.status, row.note) == ("divergence", B.FIX_NO_CUTS)
    for cut in ({"truncated": True, "total": 3}, {"truncated": False, "total": 0}):
        assert _classified({"cutsets": cut}, "docx@6sf", zeros).status == "mismatch"
    ref = {"cutsets": {"truncated": True, "total": 0}}
    assert _classified(ref, "docx@6sf", zeros[:1]).status == "mismatch"
    assert _classified(ref, "docx@6sf", [("cs/mcub", "<missing>", "0.1"), zeros[1]]).status == "mismatch"


# ---- a release commit that is not in this checkout ---------------------------------------------

MISSING_COMMIT = "0000000000000000000000000000000000000001"


def test_commit_available_tells_a_present_commit_from_an_absent_one():
    assert B.commit_available(MISSING_COMMIT) is False
    if not shutil.which("git") or not (B.REPO / ".git").exists():
        pytest.skip("not a git checkout")
    assert B.commit_available("HEAD") is True


def _run_without_release(tmp_path, monkeypatch, capsys, env=None):
    """The runner on one small tree, without exe and server, as if the release
    commit were missing. Returns (exit code, printed output, rows)."""
    from fta_web.tests.b2b import run_b2b

    monkeypatch.setattr(B, "RELEASE_COMMIT", MISSING_COMMIT)
    monkeypatch.setenv("FTA_B2B_PY2", str(tmp_path / "no_such_python"))
    monkeypatch.delenv("FTA_B2B_REQUIRE_RELEASE", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    for key, value in (env or {}).items():
        monkeypatch.setenv(key, value)
    out = tmp_path / "rows.json"
    code = run_b2b.main(["--only", "L16*", "--no-exe", "--no-server", "--json", str(out)])
    return code, capsys.readouterr().out, json.loads(out.read_text(encoding="utf-8"))


def test_runner_skips_the_release_comparison_when_its_commit_is_missing(
        tmp_path, monkeypatch, capsys):
    code, printed, rows = _run_without_release(tmp_path, monkeypatch, capsys)

    assert code == 0, "a skip is not a failure"
    release = [r for r in rows if r["path"] == "release->branch"]
    assert release and all(r["status"] == "skip" for r in release)
    assert all("is not in this checkout" in r["note"] and "0000000" in r["note"] for r in release)
    assert not [r for r in rows if r["status"] in ("error", "mismatch")]
    for path in ("cli", "api:client"):  # the paths every tree has
        ran = [r for r in rows if r["path"] == path]
        assert ran and not [r for r in ran if r["status"] == "skip"], "%s still ran" % path
    assert "SKIPPED" in printed and "release->branch" in printed
    assert "FTA_B2B_EXE_COMMIT" in printed, "the block says how to run the comparison"
    assert "::warning" not in printed, "the annotation is for GitHub Actions only"


def test_runner_fails_on_a_missing_release_commit_when_it_is_required(
        tmp_path, monkeypatch, capsys):
    code, printed, rows = _run_without_release(
        tmp_path, monkeypatch, capsys, {"FTA_B2B_REQUIRE_RELEASE": "1"})

    assert code == 1
    errors = [r for r in rows if r["status"] == "error"]
    assert errors and all(r["path"] == "release->branch" for r in errors)
    assert "FTA_B2B_REQUIRE_RELEASE" in errors[0]["note"]
    assert not [r for r in rows if r["path"] == "release->branch" and r["status"] == "skip"]


def test_runner_annotates_the_skip_in_github_actions(tmp_path, monkeypatch, capsys):
    code, printed, _ = _run_without_release(
        tmp_path, monkeypatch, capsys, {"GITHUB_ACTIONS": "true"})

    assert code == 0
    lines = [ln for ln in printed.splitlines()
             if ln.startswith("::warning title=b2b release-source comparison skipped::")]
    assert len(lines) == 1
