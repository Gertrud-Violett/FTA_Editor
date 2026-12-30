"""Files, start-up, packaging and public-file checks."""
import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
THIS = Path(__file__).resolve()


def _tracked(*prefixes):
    out = subprocess.run(["git", "ls-files", "-z", "--cached"], cwd=str(REPO), capture_output=True)
    if out.returncode != 0:
        pytest.skip("not a git checkout")
    names = [n.decode("utf-8", "replace") for n in out.stdout.split(b"\0") if n]
    names = [n for n in names if not prefixes or n.startswith(prefixes)]
    if names:
        # A file tracked locally but excluded by .gitignore is not published.
        ignored = subprocess.run(["git", "check-ignore", "--no-index", "-z", "--stdin"],
                                 input=b"\0".join(n.encode("utf-8") for n in names) + b"\0",
                                 cwd=str(REPO), capture_output=True)
        skip = {n.decode("utf-8", "replace") for n in ignored.stdout.split(b"\0") if n}
        names = [n for n in names if n not in skip]
    return names


def _text(rel):
    try:
        return (REPO / rel).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


# ------------------------------------------------------------------ public files hold no private words

_HEX_LITERAL = re.compile(r"""["']((?:[0-9a-fA-F]{2}){4,})["']""")
_SPLIT_WORD = re.compile(r"""["'][a-zA-Z]{2,5}["']\s*\+\s*["'][a-zA-Z]{2,5}["']""")


def _decodes_to_a_word(digits):
    try:
        raw = bytes.fromhex(digits)
    except ValueError:
        return False
    return len(raw) >= 4 and all(chr(b).isalpha() for b in raw)


def test_no_word_is_hidden_as_hex_digits_in_a_public_test_file():
    found = []
    for rel in _tracked("fta_web/tests/"):
        if not rel.endswith((".py", ".js", ".mjs")) or Path(rel) == THIS.relative_to(REPO):
            continue
        for m in _HEX_LITERAL.finditer(_text(rel)):
            if _decodes_to_a_word(m.group(1)):
                found.append(rel)
                break
    assert found == []


def test_no_privacy_guard_builds_its_word_list_from_split_string_pieces():
    found = []
    for rel in _tracked("fta_web/tests/acceptance/"):
        if not rel.endswith(".py"):
            continue
        text = _text(rel)
        if "git" in text and "grep" in text and _SPLIT_WORD.search(text):
            found.append(rel)
    assert found == []


@pytest.mark.parametrize("rel", ["fta_web/tests/acceptance/ccf/test_texts.py",
                                 "fta_web/tests/acceptance/whatif/test_texts.py",
                                 "fta_web/tests/acceptance/grid/test_grid_source.py"])
def test_privacy_guards_take_extra_words_only_from_the_named_file(rel):
    text = _text(rel)
    assert "FTA_PRIVATE_WORDS_FILE" in text
    assert "fromhex" not in text


# ------------------------------------------------------------------ a fixed port that is taken fails at start

def _launcher():
    import sys
    sys.path.insert(0, str(REPO / "fta_web"))
    import run
    return run


def test_a_fixed_port_that_another_process_listens_on_stops_the_start():
    import socket
    run = _launcher()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((run.config.HOST, 0))
    sock.listen(1)
    try:
        port = sock.getsockname()[1]
        with pytest.raises(SystemExit) as stop:
            run.main(["--port", str(port), "--no-browser"])
        assert "in use" in str(stop.value)
    finally:
        sock.close()


# ------------------------------------------------------------------ port 80 omits the port from Host and Origin

@pytest.mark.parametrize("host,origin,status", [
    ("127.0.0.1", None, 404),
    ("localhost", "http://localhost", 404),
    ("127.0.0.1:80", "http://127.0.0.1", 404),
    ("127.0.0.1", "http://evil.example", 403),
    ("evil.example", None, 403),
])
def test_port_80_is_accepted_the_way_a_browser_sends_it(host, origin, status):
    import sys
    sys.path.insert(0, str(REPO / "fta_web"))
    import app as app_module
    import config
    app = app_module.create_app(token="t" * 43, port=80)
    headers = {config.TOKEN_HEADER: "t" * 43}
    if origin:
        headers["Origin"] = origin
    got = app.test_client().get("/api/anything", base_url="http://" + host, headers=headers)
    assert got.status_code == status


def test_a_port_other_than_80_still_needs_the_port_in_host():
    import sys
    sys.path.insert(0, str(REPO / "fta_web"))
    import app as app_module
    import config
    app = app_module.create_app(token="t" * 43, port=28800)
    got = app.test_client().get("/api/anything", base_url="http://127.0.0.1",
                                headers={config.TOKEN_HEADER: "t" * 43})
    assert got.status_code == 403


# ------------------------------------------------------------------ files: save, open, module text

import json
import os
import stat
import sys
import tempfile

_DOC = {"title": "T", "date": "2026-01-01", "mode": "FTA",
        "tree": {"id": "root", "name": "Top", "type": "Event", "probability": 0.1,
                 "logicGate": "OR", "notes": "", "links": [], "children": []}}


@pytest.fixture
def file_client(tmp_path):
    flask = pytest.importorskip("flask")
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from fta_web.routes.files import files_bp
    from fta_web.routes.tree import tree_bp
    from fta_web.state import get_state, reset_state
    reset_state()
    app = flask.Flask(__name__)
    app.register_blueprint(files_bp)
    app.register_blueprint(tree_bp)
    app.config.update(TESTING=True)
    root = tmp_path / "root"
    root.mkdir()
    get_state().fs_root = root
    with app.test_client() as client:
        client.root = root
        yield client


def _make_unreadable(path):
    """Make ``path`` refuse every read; returns a callable that undoes it, or skips."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        create = ctypes.windll.kernel32.CreateFileW
        create.restype = wintypes.HANDLE
        create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                           wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        handle = create(str(path), 0x80000000, 0, None, 3, 0x80, None)
        assert handle not in (None, wintypes.HANDLE(-1).value)
        return lambda: ctypes.windll.kernel32.CloseHandle(handle)
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root reads every file")
    os.chmod(path, 0)
    return lambda: os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)


def test_open_of_a_file_another_program_holds_says_unreadable_without_the_folder(file_client):
    target = file_client.root / "lk.json"
    target.write_text(json.dumps(_DOC), encoding="utf-8")
    release = _make_unreadable(target)
    try:
        got = file_client.post("/api/file/open", json={"path": str(target)})
    finally:
        release()
    payload = got.get_json()
    assert got.status_code == 403
    assert payload["error"]["code"] == "PATH_REJECTED"
    assert payload["error"]["detail"]["reason"] == "unreadable"
    assert "lk.json" in payload["error"]["message"]
    assert str(file_client.root) not in payload["error"]["message"]
    assert "analysis" not in payload["error"]["message"]


def test_save_onto_a_read_only_file_is_refused_and_leaves_no_temp_copy(file_client):
    import io
    target = file_client.root / "a.json"
    file_client.post("/api/import/json", data={"file": (io.BytesIO(json.dumps(_DOC).encode()), "x.json")},
                     content_type="multipart/form-data")
    assert file_client.post("/api/file/save-as", json={"path": str(target)}).status_code == 200
    os.chmod(target, stat.S_IREAD)
    try:
        answers = [file_client.post("/api/file/save-as", json={"path": str(target), "overwrite": True}).status_code
                   for _ in range(3)]
        left = [n.name for n in file_client.root.iterdir() if n.name.startswith(".fta_save_")]
    finally:
        os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
    if sys.platform == "win32":
        assert answers == [403, 403, 403]
    assert left == []


def test_cleanup_removes_a_read_only_temp_file():
    from fta_web.routes import files
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / ".fta_save_x.tmp"
        path.write_text("x")
        os.chmod(path, stat.S_IREAD)
        files._unlink_quietly(path)
        assert not path.exists()


def test_files_module_text_does_not_describe_a_limit_that_no_longer_exists():
    from fta_web.routes import files
    assert "Known limitation" not in files.__doc__
    assert "mangled" not in files.__doc__


# ------------------------------------------------------------------ the recovery copy survives a failed write

@pytest.fixture
def recovering(tmp_path, monkeypatch):
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from AI_agent_handler import AICredentialManager
    from fta_web import recovery
    from fta_web.state import get_state, reset_state
    monkeypatch.setattr(AICredentialManager, "CREDENTIALS_DIR", tmp_path / "home")
    reset_state()
    recovery.end_session()
    state = get_state()
    state.dirty = True
    yield recovery, state
    recovery.end_session()
    reset_state()


def _copy_names(recovery, session):
    return sorted(p.name for p in recovery.directory().iterdir()
                  if p.name.startswith(session) and not p.name.endswith(".lock"))


def test_a_failed_disk_write_keeps_the_last_good_recovery_copy_and_tries_again(recovering, monkeypatch):
    recovery, state = recovering
    session = recovery.start(background=False)
    assert recovery.flush() is True
    good = _copy_names(recovery, session)
    assert len(good) == 2

    real = recovery.tempfile.mkstemp

    def refuse(*args, **kwargs):
        import errno
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(recovery.tempfile, "mkstemp", refuse)
    assert recovery.flush() is False
    assert _copy_names(recovery, session) == good
    current = recovery._session
    assert current.first_change is not None, "a new try is scheduled while the document is unsaved"

    monkeypatch.setattr(recovery.tempfile, "mkstemp", real)
    assert recovery.flush() is True
    assert _copy_names(recovery, session) == good


def test_the_writer_thread_writes_again_after_a_failed_write(recovering, monkeypatch):
    import time
    recovery, state = recovering
    monkeypatch.setattr(recovery, "DEBOUNCE_SECONDS", 0.05)
    monkeypatch.setattr(recovery, "RETRY_SECONDS", 0.2)
    session = recovery.start(background=True)
    real = recovery.tempfile.mkstemp
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError(28, "No space left on device")
        return real(*args, **kwargs)

    monkeypatch.setattr(recovery.tempfile, "mkstemp", flaky)
    recovery._on_document_event("dirty")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and len(_copy_names(recovery, session)) < 2:
        time.sleep(0.05)
    assert len(_copy_names(recovery, session)) == 2
    assert calls["n"] >= 2


def test_an_unsaved_document_that_is_now_saved_still_removes_its_copy(recovering):
    recovery, state = recovering
    session = recovery.start(background=False)
    assert recovery.flush() is True
    state.dirty = False
    assert recovery.flush() is False
    assert _copy_names(recovery, session) == []


# ------------------------------------------------------------------ the file dialog skips a junction that leaves the folder

@pytest.mark.skipif(sys.platform != "win32", reason="junctions exist on Windows only")
def test_the_listing_skips_a_junction_that_leads_out_of_the_root(tmp_path):
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from fta_web import fsbrowser
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    (root / "inside").mkdir(parents=True)
    outside.mkdir()
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "jx"), str(outside)],
                          capture_output=True, text=True)
    if made.returncode != 0:
        pytest.skip("a junction could not be made: " + made.stderr.strip())
    listing = fsbrowser.list_directory(None, root.resolve())
    assert [d["name"] for d in listing["dirs"]] == ["inside"]


@pytest.mark.skipif(sys.platform != "win32", reason="junctions exist on Windows only")
def test_the_listing_keeps_a_junction_that_stays_inside_the_root(tmp_path):
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from fta_web import fsbrowser
    root = tmp_path / "root"
    (root / "real").mkdir(parents=True)
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "jx"), str(root / "real")],
                          capture_output=True, text=True)
    if made.returncode != 0:
        pytest.skip("a junction could not be made: " + made.stderr.strip())
    listing = fsbrowser.list_directory(None, root.resolve())
    assert sorted(d["name"] for d in listing["dirs"]) == ["jx", "real"]


# ------------------------------------------------------------------ install text, licence file, documents

def test_no_install_command_for_one_extra_removes_the_working_installation():
    bad = re.compile(r"uv sync --extra (report|<name>)")
    found = []
    for rel in _tracked():
        if rel == "CHANGELOG.md" or rel.endswith((".png", ".ico", ".docx", ".xlsx", ".woff2")):
            continue
        if bad.search(_text(rel)):
            found.append(rel)
    assert found == []


def test_the_report_install_hint_is_the_inexact_sync_in_the_api_and_the_page():
    sys.path.insert(0, str(REPO / "fta_web"))
    from fta_web.routes import report
    assert "uv sync --inexact --extra report" in _text("fta_web/routes/report.py")
    assert "uv sync --inexact --extra report" in _text("fta_web/static/js/tabs/report.js")
    assert report is not None


def test_the_installer_does_not_claim_that_both_paths_leave_a_venv():
    text = _text("install.py")
    assert "Either path leaves you with a normal venv" not in text
    assert "pip installs into the Python that runs this" in text


def test_the_standalone_build_carries_the_licence_text():
    assert '"LICENSE"' in _text("build/fta_editor.spec")
    assert "`LICENSE`" in _text("build/README.md")
    assert (REPO / "LICENSE").is_file()


def test_the_eta_guide_example_has_branches_that_add_up_to_one():
    text = _text("docs/ETA_MODE.md")
    assert "Version**: 1.5.0" not in text
    first = re.findall(r"Branch 1 Success \(([0-9.]+)\).*\n.*Outcome A \(([0-9.]+)\).*\n.*Outcome B \(([0-9.]+)\).*\n.*Branch 2 Failure \(([0-9.]+)\)", text)
    assert len(first) == 1
    p1, a, b, p2 = (float(x) for x in first[0])
    assert round(p1 + p2, 9) == 1 and round(a + b, 9) == 1
    second = re.findall(r"Success Branch \(base: ([0-9.]+)\)[\s\S]*?Good Outcome \(base: ([0-9.]+)\)[\s\S]*?"
                        r"Degraded Outcome \(base: ([0-9.]+)\)[\s\S]*?Failure Branch \(base: ([0-9.]+)\)", text)
    assert len(second) == 1
    q1, c, d, q2 = (float(x) for x in second[0])
    assert round(q1 + q2, 9) == 1 and round(c + d, 9) == 1


def test_the_user_guide_does_not_say_common_cause_groups_are_missing():
    text = _text("docs/USER_GUIDE.md")
    assert "are not built in yet" not in text
    assert "put the redundant\n  events in a [CCF group](#ccf-groups-beta-factor-and-alpha-factor)" in text.replace("\r\n", "\n")
