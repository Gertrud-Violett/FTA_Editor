"""
File safety of the path-taking endpoints (external review, findings M2 and M3).

M2. The whole per-user folder (``~/.fta_editor``: the saved AI key, the UI
preferences, the recovery copies) is the editor's own. With the default
sandbox root -- the home folder -- it lies inside the root, so only a
reservation by name keeps open, Save, Save As and the folder browser away from
it. Before, only ``recovery/`` was reserved: ``ai_credentials.json`` could be
opened as an analysis (the key then travelled in the response, the recovery
copy and the next Save) or replaced by a Save As.

M3. Save As used to replace any existing file. The page asked "Replace?" only
when the name was in the folder listing, which hides dot-files and stops at
1000 entries. The server now decides: 409 ``FILE_EXISTS`` unless the request
carries ``overwrite: true``; a plain Save of the open file is not asked.

Nothing here touches the real home folder: the "home" is a temp folder and the
per-user folder is redirected into it through ``AICredentialManager``.
"""
import json
import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from AI_agent_handler import AICredentialManager  # noqa: E402

from fta_web import fsbrowser, recovery, user_prefs  # noqa: E402
from fta_web.routes.files import files_bp  # noqa: E402
from fta_web.routes.tree import tree_bp  # noqa: E402
from fta_web.state import get_state, reset_state  # noqa: E402

#: A made-up value that looks nothing like a key; the tests look for it in
#: responses and in files.
FAKE_KEY = "not-a-real-key-0000"

DOCUMENT = {
    "title": "Pump failure",
    "date": "2026-01-31",
    "mode": "FTA",
    "tree": {
        "id": "root", "name": "Top event", "type": "Root", "probability": 1.0,
        "logicGate": "OR", "notes": "", "links": [], "children": [],
    },
}


def _write_doc(path: Path, title="Existing") -> Path:
    document = dict(DOCUMENT, title=title)
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")
    return path


def _error(response):
    return json.loads(response.get_data(as_text=True))["error"]


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A stand-in home folder, with the per-user folder redirected into it."""
    home = tmp_path / "home"
    per_user = home / ".fta_editor"
    (per_user / "recovery").mkdir(parents=True)
    monkeypatch.setattr(AICredentialManager, "CREDENTIALS_DIR", per_user)
    monkeypatch.setattr(
        AICredentialManager, "CREDENTIALS_FILE", per_user / "ai_credentials.json"
    )
    (per_user / "ai_credentials.json").write_text(
        json.dumps({"provider": "openai", "api_key": FAKE_KEY}), encoding="utf-8"
    )
    (per_user / "ui_prefs.json").write_text("{}", encoding="utf-8")
    (per_user / "other.json").write_text("{}", encoding="utf-8")
    return home


@pytest.fixture
def client(home):
    flask = pytest.importorskip("flask")
    reset_state()
    app = flask.Flask(__name__)
    app.register_blueprint(files_bp)
    app.register_blueprint(tree_bp)
    app.config.update(TESTING=True)
    get_state().fs_root = home  # the default root: the home folder
    with app.test_client() as test_client:
        yield test_client


# ---- M2: the per-user folder is reserved -------------------------------------


def _per_user(home) -> Path:
    return home / ".fta_editor"


def test_open_of_the_credentials_file_is_refused(client, home):
    response = client.post(
        "/api/file/open", json={"path": str(_per_user(home) / "ai_credentials.json")}
    )
    assert response.status_code == 400
    error = _error(response)
    assert error["code"] == "PATH_REJECTED"
    assert error["detail"]["reason"] == "reserved"
    assert FAKE_KEY not in response.get_data(as_text=True)
    assert get_state().current_path is None


def test_open_through_the_tilde_form_is_refused(client, home, monkeypatch):
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    response = client.post(
        "/api/file/open", json={"path": "~/.fta_editor/ai_credentials.json"}
    )
    assert response.status_code == 400
    assert _error(response)["detail"]["reason"] == "reserved"


@pytest.mark.parametrize("name", ["ai_credentials.json", "ui_prefs.json", "other.json"])
def test_open_save_as_and_browse_refuse_every_file_in_the_per_user_folder(
    client, home, name
):
    target = _per_user(home) / name
    before = target.read_bytes()

    opened = client.post("/api/file/open", json={"path": str(target)})
    saved_as = client.post(
        "/api/file/save-as", json={"path": str(target), "overwrite": True}
    )
    new_file = client.post(
        "/api/file/save-as", json={"path": str(_per_user(home) / ("new_" + name))}
    )

    for response in (opened, saved_as, new_file):
        assert response.status_code == 400
        assert _error(response)["detail"]["reason"] == "reserved"
    assert target.read_bytes() == before
    assert not (_per_user(home) / ("new_" + name)).exists()


def test_the_folder_itself_and_its_subfolders_cannot_be_listed(client, home):
    for folder in (_per_user(home), _per_user(home) / "recovery"):
        response = client.get("/api/fs/list", query_string={"path": str(folder)})
        assert response.status_code == 400
        assert _error(response)["detail"]["reason"] == "reserved"


def test_other_folders_in_the_home_folder_still_work(client, home):
    (home / "docs").mkdir()
    saved = client.post("/api/file/save-as", json={"path": str(home / "docs" / "a.json")})
    assert saved.status_code == 200
    listing = client.get("/api/fs/list", query_string={"path": str(home)})
    assert listing.status_code == 200


def test_a_symlink_into_the_per_user_folder_is_refused(client, home):
    link = home / "innocent.json"
    try:
        link.symlink_to(_per_user(home) / "ai_credentials.json")
    except (OSError, NotImplementedError):
        pytest.skip("creating symlinks is not permitted here")
    response = client.post("/api/file/open", json={"path": str(link)})
    assert response.status_code == 400
    assert _error(response)["detail"]["reason"] == "reserved"


def _hard_link(source: Path, link: Path) -> None:
    try:
        os.link(source, link)
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip("creating hard links is not possible here")


@pytest.mark.parametrize("name", ["ai_credentials.json", "other.json"])
def test_a_hard_link_to_a_file_of_the_per_user_folder_is_refused(client, home, name):
    """A hard link is another name for the same file: the folder check by name
    cannot see it, the file's identity can."""
    (home / "docs").mkdir()
    link = home / "docs" / "innocent.json"
    _hard_link(_per_user(home) / name, link)
    before = (_per_user(home) / name).read_bytes()

    opened = client.post("/api/file/open", json={"path": str(link)})
    saved_as = client.post("/api/file/save-as", json={"path": str(link), "overwrite": True})

    for response in (opened, saved_as):
        assert response.status_code == 400
        assert _error(response)["detail"]["reason"] == "reserved"
        assert FAKE_KEY not in response.get_data(as_text=True)
    assert get_state().current_path is None
    assert (_per_user(home) / name).read_bytes() == before
    assert link.read_bytes() == before


def test_a_plain_save_onto_a_hard_link_to_the_credentials_is_refused(client, home):
    link = home / "innocent.json"
    _hard_link(_per_user(home) / "ai_credentials.json", link)
    before = link.read_bytes()
    get_state().current_path = link  # as if it had been set earlier

    response = client.post("/api/file/save")

    assert response.status_code == 400
    assert _error(response)["detail"]["reason"] == "reserved"
    assert (_per_user(home) / "ai_credentials.json").read_bytes() == before


def test_a_hard_link_to_the_credentials_file_elsewhere_is_refused(client, home, monkeypatch):
    """CREDENTIALS_FILE outside the per-user folder is compared on its own."""
    elsewhere = home / "keys"
    elsewhere.mkdir()
    (elsewhere / "ai_credentials.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        AICredentialManager, "CREDENTIALS_FILE", elsewhere / "ai_credentials.json"
    )
    link = home / "innocent.json"
    _hard_link(elsewhere / "ai_credentials.json", link)
    response = client.post("/api/file/open", json={"path": str(link)})
    assert response.status_code == 400
    assert _error(response)["detail"]["reason"] == "reserved"


def test_files_with_more_than_one_name_and_a_missing_credentials_file_still_work(
    client, home
):
    # Not the editor's file: two names of an ordinary document open and save.
    document = _write_doc(home / "plain.json", title="Plain")
    twin = home / "twin.json"
    _hard_link(document, twin)
    assert client.post("/api/file/open", json={"path": str(twin)}).status_code == 200
    assert client.post("/api/file/save").status_code == 200
    # No credentials file (never saved, or removed): nothing to compare, no error.
    (_per_user(home) / "ai_credentials.json").unlink()
    assert client.post("/api/file/open", json={"path": str(document)}).status_code == 200
    assert client.post("/api/file/save-as", json={"path": str(home / "new.json")}).status_code == 200
    # ... and with no per-user folder at all
    for child in list(_per_user(home).rglob("*"))[::-1]:
        child.unlink() if child.is_file() else child.rmdir()
    _per_user(home).rmdir()
    assert client.post("/api/file/open", json={"path": str(twin)}).status_code == 200


@pytest.mark.skipif(os.name != "nt", reason="case-insensitive file names")
def test_a_differently_cased_path_is_refused_on_windows(client, home):
    cased = str(_per_user(home) / "ai_credentials.json").upper()
    response = client.post("/api/file/open", json={"path": cased})
    assert response.status_code == 400
    assert _error(response)["detail"]["reason"] == "reserved"


def test_the_credentials_file_is_reserved_even_when_it_lies_elsewhere(
    client, home, tmp_path, monkeypatch
):
    """CREDENTIALS_FILE and CREDENTIALS_DIR are separate settings."""
    elsewhere = home / "keys"
    elsewhere.mkdir()
    (elsewhere / "ai_credentials.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        AICredentialManager, "CREDENTIALS_FILE", elsewhere / "ai_credentials.json"
    )
    response = client.post(
        "/api/file/open", json={"path": str(elsewhere / "ai_credentials.json")}
    )
    assert response.status_code == 400
    assert _error(response)["detail"]["reason"] == "reserved"


def test_the_apps_own_reads_and_writes_in_the_folder_still_work(home):
    """Settings, credentials and recovery copies do not go through the sandbox."""
    from fta_web import ai_bridge

    assert user_prefs.remember_folder(home) is True
    assert user_prefs.last_folder() == str(home)
    assert ai_bridge.load_stored_credentials()["api_key"] == FAKE_KEY
    # a recovery copy of a document is written and listed
    from fta_web.engine import WebCore

    core = WebCore()
    written = recovery._write_document(core, recovery.directory())
    assert written is not None and written.parent == _per_user(home) / "recovery"
    # ... while the same places are closed to a client path
    assert fsbrowser._is_reserved(_per_user(home) / "ai_credentials.json")
    assert fsbrowser._is_reserved(written)
    assert not fsbrowser._is_reserved(home / "docs" / "a.json")


# ---- M3: Save As does not replace a file unless told to -----------------------


def _open_document(client, path):
    response = client.post("/api/file/open", json={"path": str(path)})
    assert response.status_code == 200, response.get_data(as_text=True)


def test_save_as_onto_an_existing_file_is_409_and_leaves_it_alone(client, home):
    victim = _write_doc(home / "victim.json", title="Precious")
    before = victim.read_bytes()

    response = client.post("/api/file/save-as", json={"path": str(victim)})

    assert response.status_code == 409
    error = _error(response)
    assert error["code"] == "FILE_EXISTS"
    assert error["detail"]["name"] == "victim.json"
    assert victim.read_bytes() == before
    assert get_state().current_path is None  # nothing was adopted


def test_save_as_with_the_flag_replaces_the_file(client, home):
    victim = _write_doc(home / "victim.json", title="Precious")

    response = client.post(
        "/api/file/save-as", json={"path": str(victim), "overwrite": True}
    )

    assert response.status_code == 200
    assert json.loads(victim.read_text(encoding="utf-8"))["title"] != "Precious"
    assert response.get_json()["currentPath"] == str(victim.resolve())


def test_save_as_to_a_new_name_needs_no_flag_and_leaves_no_temp_file(client, home):
    response = client.post("/api/file/save-as", json={"path": str(home / "fresh.json")})

    assert response.status_code == 200
    assert (home / "fresh.json").is_file()
    assert sorted(p.name for p in home.iterdir() if p.is_file()) == ["fresh.json"]


def test_save_as_onto_a_hidden_file_is_409(client, home):
    hidden = _write_doc(home / ".backup.json", title="Hidden")
    before = hidden.read_bytes()

    response = client.post("/api/file/save-as", json={"path": str(hidden)})

    assert response.status_code == 409
    assert _error(response)["code"] == "FILE_EXISTS"
    assert hidden.read_bytes() == before


def test_save_as_in_a_folder_with_more_than_1000_entries_is_409(client, home, monkeypatch):
    """The listing stops at MAX_LIST_ENTRIES, so the page cannot know. Scaled
    down by lowering the cap, so the test does not create a thousand files."""
    monkeypatch.setattr(fsbrowser, "MAX_LIST_ENTRIES", 5)
    crowded = home / "crowded"
    crowded.mkdir()
    for index in range(8):
        _write_doc(crowded / ("f%02d.json" % index), title="Original %d" % index)
    listing = client.get("/api/fs/list", query_string={"path": str(crowded)}).get_json()
    assert listing["truncated"] is True
    unlisted = sorted(
        {"f%02d.json" % i for i in range(8)} - {f["name"] for f in listing["files"]}
    )
    assert unlisted

    for name in unlisted:
        before = (crowded / name).read_bytes()
        response = client.post("/api/file/save-as", json={"path": str(crowded / name)})
        assert response.status_code == 409
        assert _error(response)["code"] == "FILE_EXISTS"
        assert (crowded / name).read_bytes() == before


def test_the_real_limit_is_1000_entries(client):
    """The scaled-down test above stands for the real cap."""
    assert fsbrowser.MAX_LIST_ENTRIES == 1000


def test_a_case_variant_of_an_existing_file_is_409_where_names_are_one_file(client, home):
    existing = _write_doc(home / "Report.json", title="Mine")
    if not (home / "report.json").exists():
        pytest.skip("this file system tells Report.json and report.json apart")
    before = existing.read_bytes()

    response = client.post("/api/file/save-as", json={"path": str(home / "report.json")})

    assert response.status_code == 409
    assert existing.read_bytes() == before


def test_the_flag_must_be_a_real_boolean(client, home):
    victim = _write_doc(home / "victim.json", title="Precious")
    before = victim.read_bytes()

    for value in ("false", "true", 1, "yes"):
        response = client.post(
            "/api/file/save-as", json={"path": str(victim), "overwrite": value}
        )
        assert response.status_code == 400
        assert _error(response)["code"] == "INVALID_FIELD"
    assert victim.read_bytes() == before


def test_a_plain_save_of_the_open_file_is_not_asked(client, home):
    target = _write_doc(home / "open.json", title="Before")
    _open_document(client, target)
    added = client.post("/api/nodes", json={"parentId": "root", "name": "Added"})
    assert added.status_code in (200, 201), added.get_data(as_text=True)

    response = client.post("/api/file/save", json={})

    assert response.status_code == 200
    assert "Added" in target.read_text(encoding="utf-8")


def test_save_as_to_the_open_file_itself_asks_too(client, home):
    """Save As names a file; naming the open one is a replacement like any."""
    target = _write_doc(home / "open.json", title="Before")
    _open_document(client, target)

    asked = client.post("/api/file/save-as", json={"path": str(target)})
    confirmed = client.post(
        "/api/file/save-as", json={"path": str(target), "overwrite": True}
    )

    assert asked.status_code == 409
    assert confirmed.status_code == 200


def test_the_exclusive_create_wins_a_race_with_another_writer(client, home, monkeypatch):
    """The file appears after the existence check and before the write: the
    write must still not replace it."""
    from fta_web.routes import files as files_module

    target = home / "raced.json"
    real_mkstemp = files_module.tempfile.mkstemp

    def mkstemp_then_a_rival_creates_the_file(*args, **kwargs):
        handle, name = real_mkstemp(*args, **kwargs)
        _write_doc(target, title="Rival")
        return handle, name

    monkeypatch.setattr(
        files_module.tempfile, "mkstemp", mkstemp_then_a_rival_creates_the_file
    )

    response = client.post("/api/file/save-as", json={"path": str(target)})

    assert response.status_code == 409
    assert _error(response)["code"] == "FILE_EXISTS"
    assert json.loads(target.read_text(encoding="utf-8"))["title"] == "Rival"
    assert not [p for p in home.iterdir() if p.name.startswith(".fta_save_")]


def test_a_failed_first_save_leaves_no_empty_placeholder(client, home, monkeypatch):
    from fta_web.routes import files as files_module

    def refuse(*_args, **_kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(files_module.os, "replace", refuse)

    response = client.post("/api/file/save-as", json={"path": str(home / "never.json")})

    assert response.status_code == 403
    assert not (home / "never.json").exists()


def test_the_japanese_texts_exist_for_the_new_answers(client, home):
    victim = _write_doc(home / "victim.json")
    exists = client.post(
        "/api/file/save-as?lang=ja", json={"path": str(victim)}
    )
    reserved = client.post(
        "/api/file/open?lang=ja",
        json={"path": str(_per_user(home) / "ai_credentials.json")},
    )
    for response in (exists, reserved):
        message = _error(response)["message"]
        assert any(ord(char) > 0x3000 for char in message), message
