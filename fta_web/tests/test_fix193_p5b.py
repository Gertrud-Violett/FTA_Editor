"""Japanese texts for refused paths, the recovery copy under failed writes, two
starts on one port, and privacy guards in a folder with local-only tracked files."""
import importlib.util
import json
import logging
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ACCEPT = Path(__file__).resolve().parent / "acceptance"


# ------------------------------------------------------------------ every refusal reason has a Japanese text

# Reasons for which the general "outside the allowed folder, or invalid" text is true.
_GENERAL_TEXT_FITS = {"outside_root", "traversal", "not_a_string", "nul_byte", "empty",
                      "stream", "unresolvable"}


def _path_rejected_reasons():
    found = set()
    for rel in ("fta_web/fsbrowser.py", "fta_web/routes/files.py", "fta_web/routes/fmea.py"):
        text = (REPO / rel).read_text(encoding="utf-8")
        found.update(re.findall(r"""\breason\s*=\s*["'](\w+)["']""", text))
    found.discard("rejected")  # the base class default, never sent on its own
    return found


def test_every_refusal_reason_the_code_sends_has_a_japanese_text_or_a_true_general_one():
    from fta_web import i18n
    reasons = _path_rejected_reasons()
    assert {"unreadable", "unwritable", "reserved"} <= reasons
    missing = sorted(r for r in reasons
                     if r not in _GENERAL_TEXT_FITS
                     and "ja" not in i18n._MESSAGES.get("PATH_REJECTED:" + r, {}))
    assert missing == []


def test_an_unreadable_file_is_not_reported_in_japanese_as_outside_the_folder():
    from fta_web import i18n
    payload = {"ok": False, "error": {"code": "PATH_REJECTED", "message": "x",
                                      "detail": {"reason": "unreadable"}}}
    general = i18n.localize_message("PATH_REJECTED", "x", "ja")
    got = i18n.localize_error(payload, "ja")["error"]["message"]
    assert got != general
    assert "x" != got


# ------------------------------------------------------------------ the recovery copy, failed writes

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


def _pair(recovery, session):
    """(title in the sidecar, text of the document) or None for a missing file."""
    base = recovery.directory()
    meta = base / (session + ".meta.json")
    doc = base / (session + ".json")
    title = json.loads(meta.read_text(encoding="utf-8"))["title"] if meta.exists() else None
    text = doc.read_text(encoding="utf-8") if doc.exists() else None
    return title, text


def _doc_title(text):
    return json.loads(text).get("title") if text else None


def _only_replace_of_the_document_fails(recovery, monkeypatch):
    real = os.replace

    def replace(src, dst, *args, **kwargs):
        if str(dst).endswith(".json") and not str(dst).endswith(".meta.json"):
            raise OSError(5, "Access is denied")
        return real(src, dst, *args, **kwargs)

    monkeypatch.setattr(recovery.os, "replace", replace)
    return real


def test_a_failed_replace_of_the_document_puts_the_former_sidecar_back(recovering, monkeypatch):
    recovery, state = recovering
    session = recovery.start(background=False)
    state.core.title = "First title"
    assert recovery.flush() is True
    title, text = _pair(recovery, session)
    assert title == "First title" and _doc_title(text) == "First title"

    state.core.title = "Second title"
    real = _only_replace_of_the_document_fails(recovery, monkeypatch)
    assert recovery.flush() is False
    title, text = _pair(recovery, session)
    assert (title, _doc_title(text)) == ("First title", "First title")

    monkeypatch.setattr(recovery.os, "replace", real)
    assert recovery.flush() is True
    title, text = _pair(recovery, session)
    assert (title, _doc_title(text)) == ("Second title", "Second title")


def test_a_failed_first_replace_leaves_neither_sidecar_nor_document(recovering, monkeypatch):
    recovery, state = recovering
    session = recovery.start(background=False)
    state.core.title = "Only title"
    _only_replace_of_the_document_fails(recovery, monkeypatch)
    assert recovery.flush() is False
    assert _pair(recovery, session) == (None, None)
    names = [p.name for p in recovery.directory().iterdir() if p.name.endswith(".tmp")]
    assert names == []


# ------------------------------------------------------------------ a document that cannot be written as JSON

def _break_serialising(state):
    state.core.prepare_export_data = lambda: {"title": object()}


def test_a_document_that_cannot_be_serialised_keeps_the_last_copy_and_is_not_retried(recovering, caplog):
    recovery, state = recovering
    session = recovery.start(background=False)
    state.core.title = "Good"
    assert recovery.flush() is True
    before = _pair(recovery, session)
    assert before[0] == "Good"

    _break_serialising(state)
    caplog.set_level(logging.WARNING, logger=recovery.log.name)
    assert recovery.flush() is False
    assert _pair(recovery, session) == before, "the last good copy stays"
    assert recovery._session.first_change is None, "no timed retry is scheduled"
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1


def test_a_failed_disk_write_is_still_retried_when_the_document_is_fine(recovering, monkeypatch):
    recovery, state = recovering
    session = recovery.start(background=False)
    assert recovery.flush() is True

    def refuse(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(recovery.tempfile, "mkstemp", refuse)
    assert recovery.flush() is False
    assert recovery._session.first_change is not None


def test_the_writer_does_not_try_an_unserialisable_document_again_until_the_next_change(recovering, monkeypatch):
    recovery, state = recovering
    monkeypatch.setattr(recovery, "DEBOUNCE_SECONDS", 0.05)
    monkeypatch.setattr(recovery, "RETRY_SECONDS", 0.1)
    recovery.start(background=True)
    calls = {"n": 0}
    real = state.core.save_to_json

    def counting(*args, **kwargs):
        calls["n"] += 1
        return real(*args, **kwargs)

    state.core.save_to_json = counting
    _break_serialising(state)
    recovery._on_document_event("dirty")
    time.sleep(1.0)
    assert calls["n"] == 1
    recovery._on_document_event("dirty")
    time.sleep(0.6)
    assert calls["n"] == 2


def test_an_unserialisable_document_does_not_hold_back_the_next_good_write(recovering):
    recovery, state = recovering
    session = recovery.start(background=False)
    state.core.title = "One"
    assert recovery.flush() is True
    good = state.core.prepare_export_data
    _break_serialising(state)
    assert recovery.flush() is False
    state.core.prepare_export_data = good
    state.core.title = "Two"
    assert recovery.flush() is True
    title, text = _pair(recovery, session)
    assert (title, _doc_title(text)) == ("Two", "Two")


# ------------------------------------------------------------------ a retry that waits

def _refusing_disk(recovery, monkeypatch):
    real = recovery.tempfile.mkstemp

    def refuse(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(recovery.tempfile, "mkstemp", refuse)
    return real


def test_an_edit_while_a_retry_waits_is_what_the_next_write_holds(recovering, monkeypatch):
    recovery, state = recovering
    session = recovery.start(background=False)
    state.core.title = "Old"
    assert recovery.flush() is True
    real = _refusing_disk(recovery, monkeypatch)
    state.core.title = "Edited"
    assert recovery.flush() is False
    state.core.title = "Edited again"
    recovery._on_document_event("dirty")
    monkeypatch.setattr(recovery.tempfile, "mkstemp", real)
    assert recovery.flush() is True
    title, text = _pair(recovery, session)
    assert (title, _doc_title(text)) == ("Edited again", "Edited again")


def test_a_save_while_a_retry_waits_removes_the_copy_and_the_retry(recovering, monkeypatch):
    recovery, state = recovering
    session = recovery.start(background=False)
    assert recovery.flush() is True
    _refusing_disk(recovery, monkeypatch)
    assert recovery.flush() is False
    state.dirty = False
    recovery._on_document_event("saved")
    assert recovery.flush() is False
    assert _pair(recovery, session) == (None, None)
    assert recovery._session.first_change is None


def test_the_end_of_the_session_while_a_retry_waits_writes_nothing_afterwards(recovering, monkeypatch):
    recovery, state = recovering
    monkeypatch.setattr(recovery, "DEBOUNCE_SECONDS", 0.05)
    monkeypatch.setattr(recovery, "RETRY_SECONDS", 0.2)
    session = recovery.start(background=True)
    real = recovery.tempfile.mkstemp
    state_calls = {"n": 0}

    def refuse(*args, **kwargs):
        state_calls["n"] += 1
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(recovery.tempfile, "mkstemp", refuse)
    recovery._on_document_event("dirty")
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and state_calls["n"] < 1:
        time.sleep(0.02)
    assert state_calls["n"] >= 1
    recovery.end_session()
    monkeypatch.setattr(recovery.tempfile, "mkstemp", real)
    time.sleep(0.8)
    left = [p.name for p in recovery.directory().iterdir() if p.name.startswith(session)]
    assert left == []


# ------------------------------------------------------------------ two starts on one fixed port

_DRIVER = ("import sys; sys.path.insert(0, sys.argv[1]); import run; "
           "run._port_is_free = lambda port: True; sys.exit(run.main(sys.argv[2:]))")


def _env(tmp_path):
    env = dict(os.environ)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env.update(HOME=str(home), USERPROFILE=str(home),
               HTTPS_PROXY="http://127.0.0.1:9", HTTP_PROXY="http://127.0.0.1:9",
               NO_PROXY="127.0.0.1,localhost")
    return env


def _free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_a_second_start_whose_probe_passed_still_stops_when_the_port_is_taken(tmp_path):
    port = _free_port()
    env = _env(tmp_path)
    first = subprocess.Popen([sys.executable, "-X", "utf8", "-c", _DRIVER, str(REPO / "fta_web"),
                              "--port", str(port), "--no-browser"], cwd=str(REPO), env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    second = None
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail("the first server did not come up")
        second = subprocess.Popen([sys.executable, "-X", "utf8", "-c", _DRIVER, str(REPO / "fta_web"),
                                   "--port", str(port), "--no-browser"], cwd=str(REPO), env=env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            code = second.wait(timeout=15)
        except subprocess.TimeoutExpired:
            pytest.fail("the second server stayed alive on a port that is taken")
        assert code != 0
        assert "in use" in second.stderr.read().decode("utf-8", "replace")
        assert first.poll() is None
    finally:
        for proc in (second, first):
            if proc is not None and proc.poll() is None:
                proc.kill()
            if proc is not None:
                proc.wait(timeout=10)
                if proc.stderr:
                    proc.stderr.close()


# ------------------------------------------------------------------ privacy guards skip what .gitignore excludes

_GUARDS = ["ccf/test_texts.py", "whatif/test_texts.py", "grid/test_grid_source.py"]


def _load_guard(rel):
    path = ACCEPT / rel
    sys.path.insert(0, str(path.parent))
    try:
        spec = importlib.util.spec_from_file_location("guard_" + rel.replace("/", "_").replace(".", "_"), path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(path.parent))
    return module


@pytest.mark.parametrize("rel", _GUARDS)
def test_a_guard_does_not_list_a_tracked_file_that_gitignore_excludes(rel, tmp_path):
    repo = tmp_path / "repo"
    (repo / "kept").mkdir(parents=True)
    (repo / "localonly").mkdir()
    (repo / ".gitignore").write_text("localonly/\n", encoding="utf-8")
    (repo / "kept" / "a.txt").write_text("fine\n", encoding="utf-8")
    (repo / "localonly" / "b.txt").write_text("local\n", encoding="utf-8")
    run = lambda *args: subprocess.run(["git", *args], cwd=str(repo), capture_output=True, check=True)
    run("init", "-q")
    run("add", ".gitignore", "kept/a.txt")
    run("add", "-f", "localonly/b.txt")
    module = _load_guard(rel)
    for name in ("REPO_ROOT", "REPO"):
        if hasattr(module, name):
            setattr(module, name, repo)
    if hasattr(module, "W"):
        module.W.REPO_ROOT = repo
    listed = module._listed_files("--cached")
    assert "kept/a.txt" in listed
    assert "localonly/b.txt" not in listed


# ------------------------------------------------------------------ the server the launcher binds

def _launcher():
    sys.path.insert(0, str(REPO / "fta_web"))
    import run
    return run


def test_debug_mode_stays_off_whatever_the_environment_says(monkeypatch):
    monkeypatch.setenv("FLASK_DEBUG", "1")
    run = _launcher()
    app = run.create_app(token="t", port=5999, fs_root=run.config.DEFAULT_FS_ROOT)
    server = run._bind_server(app, 0)
    try:
        assert app.debug is False
    finally:
        server.server_close()


def test_a_port_lost_only_when_listening_is_reported_like_one_lost_at_the_bind(monkeypatch):
    run = _launcher()

    def refused(self):
        raise OSError("address already in use")

    monkeypatch.setattr("socketserver.TCPServer.server_activate", refused)
    app = run.create_app(token="t", port=5999, fs_root=run.config.DEFAULT_FS_ROOT)
    with pytest.raises(run._PortTaken):
        run._bind_server(app, 0)


def test_text_that_cannot_be_encoded_is_not_taken_for_a_refused_disk_write(recovering, tmp_path):
    recovery, state = recovering[0], recovering[1]
    core = state.core
    core.title = "x\ud800"
    assert recovery._write_document(core, tmp_path) is recovery._UNSERIALISABLE
