"""
File and export endpoints -- opening, saving, and downloading the document.

This is the blueprint that reaches the real filesystem, so read
``fta_web/fsbrowser.py`` first: it holds the sandbox rules and the reasoning
behind them. Nothing here builds a path by hand. Every path that arrives from
the client goes through ``fsbrowser.resolve_for_open`` /
``resolve_for_write`` / ``list_directory``, and those are the only functions
that turn client text into something ``open()`` ever sees.

Endpoints
---------
==============================  ==========================================
``GET  /api/fs/home``           where the picker should start
``POST /api/fs/root/choose``    let the person pick another allowed folder
``GET  /api/examples``          the analyses that ship with the app
``POST /api/examples/open``     open one of them as an untitled copy
``GET  /api/fs/list``           one directory, filtered to openable files
``POST /api/file/open``         replace the document from a file on disk
``POST /api/file/save``         write back to the current path
``POST /api/file/save-as``      write to a new path and adopt it
``GET  /api/export/{json,xml,xlsx}``  download a rendering of the document
``POST /api/import/json``       replace the document from an upload
``GET  /api/recovery``          unsaved work left by an editor that crashed
``POST /api/recovery/restore``  open one of those copies, untitled
``POST /api/recovery/discard``  remove one of those copies
==============================  ==========================================

Decisions to know about
--------------------------------------
**Open and import build a throwaway ``FTACore`` first.** ``load_from_json``
mutates in place and reports failure by return value, so loading straight into
the live core would leave a half-replaced document behind on a bad file. The
new core is built, loaded and only then swapped in under the lock, which makes
a failed open a no-op for the user's work.

**Open, an example and import refuse to discard unsaved changes**, as
``POST /api/new`` does: 409 ``UNSAVED_CHANGES`` unless the request carries
``force: true`` (a form field ``force=true`` on the multipart import).
The server checks because a page knows about its own edits only: with the
editor open in two tabs, a Load in the tab that looked clean would replace what the
other tab had not saved, without a question. The page still asks first (it
is the side that can show a dialog) and sends ``force`` once the user chose
to discard; the server's refusal is what catches the case the page cannot
see. The check is made under the lock, at the moment the document would be
replaced, and after every other check: a request that would fail anyway
(a bad path, an unreadable file) fails as it always did.

**Import leaves ``currentPath`` null and the document dirty.** The bytes came
from the browser, not from a file this server can write back to, so there is
nothing to Save to; the next Save answers 409 ``NO_CURRENT_PATH`` and the
frontend sends the user to Save As. Marking it dirty is what makes
``POST /api/new`` warn before throwing the import away.

**An example opens as an untitled copy.** The bundled examples live in the
app's own folder (``config.EXAMPLES_DIR``), which is normally outside the
sandbox root and, in the packaged app, inside the installation. Opened
through ``/api/file/open`` (when the root happened to include them) an example
kept its path, and the next Save wrote over the file that ships with the app.
``POST /api/examples/open`` takes a *name from the listing*, never a path,
installs the document with ``currentPath`` null and clears the core's own
record of where it was read from, so Save answers 409 ``NO_CURRENT_PATH`` and
the frontend goes to Save As. Nothing can be written into the examples folder
through these two endpoints, and nothing outside it can be read.

**The last folder is remembered, as a suggestion.** A successful open or
Save As stores the file's folder (``user_prefs``); ``/api/fs/home`` offers it
as ``cwd`` when the document has no path of its own. It is confined to the
sandbox root when it is read back, like any client path.

**Saves are atomic.** The document is written to a temp file beside the target
and then ``os.replace``d onto it. ``save_to_json`` opens the target with
``'w'``, which truncates before writing, so a full disk part-way through a
direct save would leave the user with a truncated analysis and no backup. A
rename cannot half-happen.

**Exports never touch the sandbox.** They are downloads: written to a temp
file outside the user's tree, read back, deleted in a ``finally``, and
streamed from memory. Nothing is left behind on any path, including failure,
and an export cannot overwrite a file by accident.
"""
from __future__ import annotations

import copy
import importlib.util
import io
import json
import os
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from flask import Blueprint, request, send_file

try:  # normal package import: ``import fta_web.routes.files``
    from .. import ccf, config, fsbrowser, user_prefs
    from ..config import ALLOWED_OPEN_EXTENSIONS, MAX_TREE_DEPTH, MAX_UPLOAD_BYTES
    from ..errors import (
        FILE_EXISTS,
        INVALID_FIELD,
        INVALID_JSON,
        NO_CURRENT_PATH,
        PATH_REJECTED,
        UNSAVED_CHANGES,
        ApiError,
        api_error_response,
        ok_response,
    )
    from ..engine import WebCore
    from ..excel_events import export_view, export_xlsx, export_xml
    from ..numfmt import DEFAULT_SIG_FIGS, clamp_sig_figs
    from .. import folder_picker, recovery
    from ..state import _emit as notify_document_event
    from ..state import get_state, load_warning_issues
    from ..tree_ops import tree_height
except ImportError:  # fallback: ``fta_web/`` itself is on sys.path
    import ccf  # type: ignore[no-redef]
    import config  # type: ignore[no-redef]
    import fsbrowser  # type: ignore[no-redef]
    import user_prefs  # type: ignore[no-redef]
    from config import (  # type: ignore[no-redef]
        ALLOWED_OPEN_EXTENSIONS,
        MAX_TREE_DEPTH,
        MAX_UPLOAD_BYTES,
    )
    from errors import (  # type: ignore[no-redef]
        FILE_EXISTS,
        INVALID_FIELD,
        INVALID_JSON,
        NO_CURRENT_PATH,
        PATH_REJECTED,
        UNSAVED_CHANGES,
        ApiError,
        api_error_response,
        ok_response,
    )
    from engine import WebCore  # type: ignore[no-redef]
    from excel_events import export_view, export_xlsx, export_xml  # type: ignore[no-redef]
    from numfmt import DEFAULT_SIG_FIGS, clamp_sig_figs  # type: ignore[no-redef]
    import folder_picker  # type: ignore[no-redef]
    import recovery  # type: ignore[no-redef]
    from state import _emit as notify_document_event  # type: ignore[no-redef]
    from state import get_state, load_warning_issues  # type: ignore[no-redef]
    from tree_ops import tree_height  # type: ignore[no-redef]

# Both import paths above have already put fta_web/core on sys.path.
from FTA_Editor_core import FTACore  # noqa: E402

files_bp = Blueprint("files", __name__, url_prefix="/api")

# ---------------------------------------------------------------------------
# Error codes owned by this blueprint.
#
# errors.py holds the shared vocabulary; these two are local for the same
# reason app.py keeps its transport-level codes local -- promote them into
# errors.py if anything else ever needs them. PAYLOAD_TOO_LARGE deliberately
# repeats the string app.py's 413 handler emits, so an oversized import looks
# the same to the frontend whether Flask's MAX_CONTENT_LENGTH caught it or we
# did.
# ---------------------------------------------------------------------------
EXPORT_UNAVAILABLE = "EXPORT_UNAVAILABLE"
PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
PICKER_UNAVAILABLE = "PICKER_UNAVAILABLE"
PICKER_BUSY = "PICKER_BUSY"

#: Named in the "no openpyxl" failure so the remedy travels with the error
#: instead of living only in the docs -- the same policy rendering.py applies
#: to a missing Graphviz.
EXCEL_MISSING_MESSAGE = (
    "Excel export needs the 'openpyxl' package, which is not installed on "
    "this machine. Install it with:\n"
    "\n"
    "    pip install openpyxl\n"
    "\n"
    "(or 'python3 -m pip install openpyxl' if 'pip' is not on your PATH), "
    "then restart the editor. JSON and XML export do not need it."
)

XLSX_MIME = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)

#: Multipart field names accepted by /api/import/json, in order of preference.
#: More than one so that a script may use the usual names; any other
#: single file part is accepted too (see _uploaded_file).
UPLOAD_FIELDS = ("file", "json", "upload", "tree")

# Mode for a newly created save file. mkstemp makes its file 0600, which would
# silently make every new analysis owner-only -- stricter than the desktop
# editor and surprising on a shared drive. The umask is read once at import
# (single-threaded, before any request) because reading it requires
# temporarily clearing it, which is not safe to do with requests in flight.
def _default_file_mode() -> int:
    current = os.umask(0)
    os.umask(current)
    return 0o666 & ~current


_NEW_FILE_MODE = _default_file_mode()


@files_bp.errorhandler(ApiError)
def _handle_api_error(exc: ApiError):
    # Registered on the blueprint as well as the app (see routes/tree.py) so
    # the blueprint returns the documented envelope wherever it is mounted.
    return api_error_response(exc)


@files_bp.errorhandler(fsbrowser.PathRejected)
def _handle_path_rejected(exc: fsbrowser.PathRejected):
    """Every sandbox refusal becomes one error code: ``PATH_REJECTED``.

    One code, because the client's recovery is always the same -- pick a
    different path -- and because a per-rule code would tell an attacker
    which check fired. ``detail.reason`` carries that distinction for the log
    and for the frontend's wording; it never names anything outside the root.
    """
    detail = {"reason": exc.reason}
    # What a refusal adds for the page's own wording (the root and the
    # relaunch command of an outside_root); never the refused path.
    detail.update(getattr(exc, "detail", None) or {})
    return api_error_response(ApiError(PATH_REJECTED, str(exc), exc.status, detail))


@files_bp.record_once
def _adopt_app_fs_root(setup_state) -> None:
    """Copy the app's configured sandbox root onto the shared AppState.

    ``create_app(fs_root=...)`` stores the root in ``app.config`` while
    everything at runtime reads ``AppState.fs_root``; without this bridge
    ``run.py --root`` would be accepted, printed at startup, and then ignored
    -- leaving the sandbox pointing at the whole home directory. Runs once, at
    blueprint registration, so ``AppState.fs_root`` stays the single source of
    truth for every request (and stays overridable by tests, which set it
    after building the app).
    """
    root = setup_state.app.config.get("FTA_FS_ROOT")
    if root:
        get_state().fs_root = Path(root)


# ---- request helpers -----------------------------------------------------


def _body() -> Dict[str, Any]:
    """The request's JSON object. An absent body is an empty object."""
    data = request.get_json(silent=True)
    if data is None:
        if not request.get_data():
            return {}
        raise ApiError(INVALID_JSON, "Request body must be a JSON object.", 400)
    if not isinstance(data, dict):
        raise ApiError(INVALID_JSON, "Request body must be a JSON object.", 400)
    return data


def _required_path(payload: Dict[str, Any]) -> Any:
    """The raw ``path`` field, unvalidated -- fsbrowser does that."""
    if "path" not in payload:
        raise ApiError(INVALID_FIELD, "'path' is required.", 400, {"field": "path"})
    return payload["path"]


def _force_flag(value: Any) -> bool:
    """The ``force`` of a request that replaces the document.

    A real boolean only, as for ``POST /api/new``: bool("false") is True, and
    this flag is the one thing between the user's unsaved work and the bin.
    A multipart form has no booleans, so there (and only there) the texts
    ``true`` and ``false`` are read.
    """
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    raise ApiError(INVALID_FIELD, "'force' must be true or false.", 400,
                   {"field": "force", "value": value})


def _form_force_flag() -> bool:
    """``force`` of a multipart request: absent, ``true`` or ``false``."""
    value = request.form.get("force")
    if value is None or value in ("true", "false"):
        return value == "true"
    raise ApiError(INVALID_FIELD, "'force' must be true or false.", 400,
                   {"field": "force", "value": value})


def _overwrite_flag(value: Any) -> bool:
    """The ``overwrite`` of a Save As: a real boolean or absent (as ``force``:
    "false" and 1 are not accepted as a yes to replacing a file)."""
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    raise ApiError(INVALID_FIELD, "'overwrite' must be true or false.", 400,
                   {"field": "overwrite", "value": value})


def _file_exists_error(target: Path) -> ApiError:
    """409 for a Save As that would replace ``target``. Names the file, not
    the path; nothing was written."""
    return ApiError(
        FILE_EXISTS,
        "'%s' already exists. Nothing was written. Send {\"overwrite\": true} "
        "to replace it, or choose another name." % target.name,
        409,
        {"name": target.name},
    )


def _refuse_unsaved(state, force: bool) -> None:
    """409 ``UNSAVED_CHANGES`` when the document about to be replaced has
    unsaved changes and the request does not say to discard them. Call with
    ``state.lock`` held, immediately before the replacement."""
    if state.dirty and not force:
        raise ApiError(
            UNSAVED_CHANGES,
            "The current analysis has unsaved changes. "
            "Save it, or resend with {\"force\": true} to discard them.",
            409,
        )


def _fs_root() -> Path:
    """The sandbox root for this request, resolved."""
    return fsbrowser.resolve_root(get_state().fs_root)


# ---- response helpers ----------------------------------------------------


def _document_payload(state) -> Dict[str, Any]:
    """The whole-document view returned by open and import."""
    core = state.core
    return {
        "tree": copy.deepcopy(core.get_data()),
        "metadata": core.get_metadata(),
        "zeroNodes": core.get_zero_probability_nodes(),
        "currentPath": str(state.current_path) if state.current_path else None,
        "dirty": state.dirty,
        "canUndo": state.can_undo,
        "canRedo": state.can_redo,
        "analysis": ccf.public_analysis(getattr(core, "analysis", None)),
        "sessionWarnings": copy.deepcopy(state.session_warnings),
        **state.revision_fields(),
    }


def _install_document(state, core: FTACore, path: Optional[Path],
                      dirty: bool) -> None:
    """Make ``core`` the live document. Caller holds ``state.lock``.

    ``reset()`` is what clears the undo/redo stacks -- they are private to
    AppState and this is the supported way to drop them -- and it also clears
    the path and the dirty flag, which are then set to the values this load
    implies. The freshly loaded core replaces the empty one reset() made.
    (Its ``mode`` is already FTA or ETA: ``WebCore.load_from_json`` stores
    the canonical mode, for these routes and the CLI alike.)
    """
    state.reset()
    state.core = core
    state.current_path = path
    state.dirty = dirty
    if dirty:
        # Not through mark_dirty() (the revision went up in reset()), so the
        # recovery copy is told here: an imported document exists only in
        # memory until it is saved.
        notify_document_event("dirty")
    # reset() emptied the session warnings; the new document's own load
    # repairs are the first entries of its session.
    state.add_session_warnings(
        load_warning_issues(getattr(core, "last_load_warnings", None) or [])
    )


# ---- filesystem browsing -------------------------------------------------


@files_bp.get("/fs/home")
def fs_home():
    """Where the file picker should open.

    ``cwd`` is the folder of the open document when there is one, so Save As
    lands next to the file the user is editing. A document with no path (new,
    imported, an example) starts in the folder last opened from or saved to.
    A ``current_path`` or
    a remembered folder that no longer resolves inside the root (the sandbox
    moved, the folder is gone) falls back to the root rather than reporting a
    folder the picker would then refuse to list.
    """
    state = get_state()
    root = _fs_root()
    with state.lock:
        current = state.current_path

    cwd = root
    if current is not None:
        try:
            resolved = fsbrowser.resolve_in_root(str(current), root)
            if resolved.parent.is_dir():
                cwd = resolved.parent
        except fsbrowser.PathRejected:
            cwd = root
    else:
        cwd = _remembered_folder(root) or root
    # canChooseRoot: whether "Change folder..." can open a dialog on this
    # computer (POST /api/fs/root/choose). When it cannot, the page shows
    # `relaunch`, the command that starts the editor on another folder.
    return ok_response(
        root=str(root),
        cwd=str(cwd),
        canChooseRoot=folder_picker.available(),
        relaunch=fsbrowser.relaunch_with_root(),
    )


# ---- changing the allowed folder --------------------------------------------


def _refuse_any_input() -> None:
    """400 unless the request carries nothing: no body (an empty JSON object
    is tolerated, it is what the page's ``api.post`` sends), no form, no
    file, no query parameter other than the language.

    This is the whole point of the endpoint. The folder is chosen by the
    person, in a dialog; a request cannot name it. Refusing every input,
    rather than ignoring a ``path`` it does not read, means a client that
    believes it can pass one finds out at once -- and that no later change
    to this function can start honouring a field by accident. Nothing of the
    input is echoed back.
    """
    refusal = ApiError(
        INVALID_FIELD,
        "This request takes no input. The folder is chosen in a dialog the "
        "editor opens on this computer; a request cannot name it.",
        400,
        {"field": "body"},
    )
    if any(key != "lang" for key in request.args):
        raise refusal
    raw = request.get_data(cache=True)
    if raw and raw.strip():
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            raise refusal
        if not (isinstance(parsed, dict) and not parsed):
            raise refusal
    if request.form or request.files:
        raise refusal


@files_bp.post("/fs/root/choose")
def fs_root_choose():
    """Let the person at this computer choose another allowed folder.

    The sandbox root could only be set when the editor started (``--root``).
    This changes it for the running session, and in one way only: the server
    opens the operating system's folder dialog (``folder_picker.py``) and the
    folder picked there becomes the root. **The request names nothing** --
    see :func:`_refuse_any_input` -- so a page or a script holding the token
    cannot point the editor anywhere; it can only make the dialog appear.

    The request waits while the dialog is open. Answers:

    * ``{changed: true, root, currentPath, documentUntitled}`` -- the folder
      chosen went through the same normalisation as ``--root``
      (``fsbrowser.resolve_root``) and is the root now.
    * ``{changed: false, cancelled: true, root}`` -- the dialog was closed;
      nothing changed.
    * 501 ``PICKER_UNAVAILABLE`` -- no dialog can be shown here (no display,
      a packaged build without one). ``detail.relaunch`` is the command that
      starts the editor on another folder.
    * 409 ``PICKER_BUSY`` -- a dialog is already open.

    **The document is never lost.** If its file is inside the new root it
    keeps its path. If not, it becomes untitled (``documentUntitled``): Save
    then asks where, as for a new analysis, because the old place can no
    longer be written. Its content, its undo history and its modified flag
    are untouched.

    The remembered folder (``lastFolder``) needs no step of its own: it is
    checked against the root each time it is read (``_remembered_folder``).
    """
    _refuse_any_input()
    state = get_state()
    try:
        current_root: Optional[Path] = _fs_root()
    except fsbrowser.PathRejected:
        current_root = None  # the root has gone (an unplugged drive): choose another

    try:
        chosen = folder_picker.pick(str(current_root) if current_root else None)
    except folder_picker.PickerBusy as exc:
        raise ApiError(PICKER_BUSY, str(exc), 409)
    except folder_picker.PickerUnavailable as exc:
        raise ApiError(
            PICKER_UNAVAILABLE,
            "A folder chooser cannot be opened on this computer. To work in "
            "another folder, close the editor and start it with that folder "
            "as its root: %s" % fsbrowser.relaunch_with_root(),
            501,
            {"reason": exc.reason, "relaunch": fsbrowser.relaunch_with_root()},
        )

    if chosen is None:
        return ok_response(changed=False, cancelled=True,
                           root=str(current_root) if current_root else None)

    try:
        # Exactly what run.py does with --root: expanduser, resolve, and it
        # must be a directory.
        new_root = fsbrowser.resolve_root(chosen)
    except fsbrowser.PathRejected as exc:
        # The dialog returned something that is not a usable folder (removed
        # meanwhile, a virtual location). Nothing changes.
        raise fsbrowser.PathRejected(
            "The folder that was chosen cannot be used. The allowed folder "
            "was not changed.",
            reason="not_a_directory",
            status=400,
        ) from exc

    with state.lock:
        state.fs_root = new_root
        untitled = False
        if state.current_path is not None:
            try:
                state.current_path = fsbrowser.resolve_in_root(str(state.current_path), new_root)
            except fsbrowser.PathRejected:
                # Outside the new root: Save could no longer write there.
                state.current_path = None
                state.core.last_saved_file = None
                untitled = True
        return ok_response(
            changed=new_root != current_root,
            cancelled=False,
            root=str(new_root),
            currentPath=str(state.current_path) if state.current_path else None,
            dirty=state.dirty,
            documentUntitled=untitled,
        )


def _remembered_folder(root: Path) -> Optional[Path]:
    """The folder last used, if it is still a folder inside ``root``.

    The stored text is treated as a client path: it goes through
    ``resolve_in_root`` (a file anybody can edit must not be able to point
    the picker outside the sandbox), and a refusal means "nothing remembered".
    """
    remembered = user_prefs.last_folder()
    if not remembered:
        return None
    try:
        folder = fsbrowser.resolve_in_root(remembered, root)
    except fsbrowser.PathRejected:
        return None
    return folder if os.path.isdir(folder) else None


@files_bp.get("/fs/list")
def fs_list():
    """One directory's contents. ``?path=`` defaults to the sandbox root.

    ``?ext=.csv,.xlsx`` lists those file types instead of the default
    ``.json``; only ``config.LISTABLE_EXTENSIONS`` are accepted (400
    ``INVALID_FIELD`` otherwise).
    """
    root = _fs_root()
    raw_ext = request.args.get("ext")
    try:
        extensions = fsbrowser.parse_list_extensions(raw_ext)
    except ValueError as exc:
        raise ApiError(INVALID_FIELD, str(exc), 400, {"field": "ext", "value": raw_ext})
    return ok_response(
        **fsbrowser.list_directory(request.args.get("path"), root, extensions)
    )


# ---- bundled examples ----------------------------------------------------


def _example_files() -> Dict[str, Path]:
    """``{file name: path}`` for the examples that ship with the app.

    This listing is the allow-list of ``POST /api/examples/open``: a name is
    looked up here and nothing else is opened, so client text never becomes
    part of a path. Only regular ``.json`` files directly in the folder; a
    symbolic link is skipped, so nothing placed there can lead a read out of
    it.
    """
    found: Dict[str, Path] = {}
    try:
        with os.scandir(config.EXAMPLES_DIR) as entries:
            for entry in entries:
                try:
                    if entry.name.startswith(".") or entry.is_symlink():
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if Path(entry.name).suffix.lower() != ".json":
                    continue
                found[entry.name] = Path(entry.path)
    except OSError:
        # No examples folder (a damaged installation): an empty list, not a 500.
        return {}
    return dict(sorted(found.items(), key=lambda item: item[0].lower()))


def _example_summary(name: str, path: Path) -> Dict[str, Any]:
    """``{name, title, mode}`` for the list. A file that cannot be read keeps
    its place with a null title; opening it then says what is wrong."""
    title = None
    mode = None
    try:
        if path.stat().st_size <= fsbrowser.MAX_OPEN_BYTES:
            with open(path, "r", encoding="utf-8-sig") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                if isinstance(data.get("title"), str) and data["title"].strip():
                    title = data["title"].strip()
                if isinstance(data.get("mode"), str) and data["mode"].strip().upper() in ("FTA", "ETA"):
                    mode = data["mode"].strip().upper()
    except (OSError, ValueError, RecursionError):
        pass
    return {"name": name, "title": title, "mode": mode}


@files_bp.get("/examples")
def list_examples():
    """The analyses that ship with the app: ``examples: [{name, title, mode}]``."""
    return ok_response(
        examples=[_example_summary(name, path) for name, path in _example_files().items()]
    )


@files_bp.post("/examples/open")
def open_example():
    """Replace the document with a copy of a bundled example. Body: ``{name}``.

    ``name`` is one of the names ``GET /api/examples`` lists. The document is
    installed untitled (``currentPath`` null) and unmodified: Save goes to
    Save As, so the bundled file is never written. Like ``/api/file/open``
    it answers 409 ``UNSAVED_CHANGES`` rather than replace unsaved work,
    unless the body has ``force: true``.
    """
    payload = _body()
    force = _force_flag(payload.get("force"))
    name = payload.get("name")
    if not isinstance(name, str) or not name:
        raise ApiError(INVALID_FIELD, "'name' is required.", 400, {"field": "name"})
    target = _example_files().get(name)
    if target is None:
        # Never echoed back: the value may be a path somebody hoped to read.
        raise ApiError(
            INVALID_FIELD,
            "There is no example with that name.",
            404,
            {"field": "name"},
        )

    loaded = WebCore()
    ok, error = loaded.load_from_json(str(target))
    if not ok:
        raise ApiError(
            INVALID_JSON,
            "'%s' could not be read as an FTA analysis: %s"
            % (target.name, error or "unrecognised format"),
            400,
            {"reason": "load_failed"},
        )
    # load_from_json() remembers the file it read. Cleared, as for an import:
    # nothing may later write the user's analysis over the bundled example.
    loaded.last_saved_file = None
    _refuse_too_deep(loaded, target.name)

    state = get_state()
    with state.lock:
        _refuse_unsaved(state, force)
        _install_document(state, loaded, None, dirty=False)
        return ok_response(
            example=name, warnings=_load_warnings(loaded), **_document_payload(state)
        )


# ---- open / save ---------------------------------------------------------


@files_bp.post("/file/open")
def file_open():
    """Replace the document with the contents of a JSON file on disk.

    Body: ``{path, force?}``. 409 ``UNSAVED_CHANGES`` when the current
    document has unsaved changes and ``force`` is not true.
    """
    payload = _body()
    raw_path = _required_path(payload)
    force = _force_flag(payload.get("force"))
    state = get_state()
    target = fsbrowser.resolve_for_open(raw_path, _fs_root())

    # Read outside the lock: the file may be large and the parse is the slow
    # part of this request. Nothing shared is touched until the swap below.
    _refuse_if_unreadable(target)
    loaded = WebCore()
    ok, error = loaded.load_from_json(str(target))
    if not ok:
        # The message names the file, never the full path: the client already
        # knows the path it sent, and the vendored loader's own text can
        # contain one.
        raise ApiError(
            INVALID_JSON,
            "'%s' could not be read as an FTA analysis: %s"
            % (target.name, error or "unrecognised format"),
            400,
            {"reason": "load_failed"},
        )
    _refuse_too_deep(loaded, target.name)

    with state.lock:
        _refuse_unsaved(state, force)
        _install_document(state, loaded, target, dirty=False)
        response = ok_response(warnings=_load_warnings(loaded), **_document_payload(state))
    # After the lock: this writes a small file, and no request should wait
    # for the disk behind it.
    user_prefs.remember_folder(target.parent)
    return response


def _refuse_if_unreadable(target: Path) -> None:
    """A path refusal when the OS will not let this process read ``target``.

    A file another program holds without read sharing is not a bad document;
    the loader would report it as one, with the full path in its text. The
    refusal names the file and the OS reason only.
    """
    try:
        with open(target, "rb") as handle:
            handle.read(1)
    except PermissionError as exc:
        raise fsbrowser.PathRejected(
            "'%s' cannot be read: permission denied." % target.name,
            reason="unreadable",
            status=403,
        ) from exc
    except OSError as exc:
        raise fsbrowser.PathRejected(
            "'%s' cannot be read (%s)." % (target.name, exc.strerror or type(exc).__name__),
            reason="unreadable",
        ) from exc


def _refuse_too_deep(core: FTACore, label: str) -> None:
    """400 for a tree deeper than ``MAX_TREE_DEPTH``, before it is installed.

    Such a tree loads, but every payload deep-copies it and fails with
    RecursionError (~245 levels): installing it replaced the user's document
    and then answered 500 to the open and to nearly every request after it.
    """
    depth = tree_height(core.get_data())
    if depth > MAX_TREE_DEPTH:
        raise ApiError(
            INVALID_JSON,
            "'%s' could not be read as an FTA analysis: the tree is %d levels "
            "deep, and the editor supports at most %d." % (label, depth, MAX_TREE_DEPTH),
            400,
            {"reason": "too_deep", "depth": depth, "limit": MAX_TREE_DEPTH},
        )


def _load_warnings(core: FTACore) -> list:
    """What the loader had to repair (D19/D20: root id, duplicate ids).

    Each entry is ``{kind, old_id, new_id, name?, message}`` as the core
    records it. Surfaced so the UI can tell the user that the file it opened
    is not byte-for-byte the tree on screen.
    """
    return copy.deepcopy(getattr(core, "last_load_warnings", None) or [])


@files_bp.post("/file/save")
def file_save():
    """Write the document back to the path it was opened from or saved to.

    The answer carries the document's metadata: a save fills an empty date, and the
    page must show the date the file now holds."""
    state = get_state()
    root = _fs_root()
    with state.lock:
        if state.current_path is None:
            raise ApiError(
                NO_CURRENT_PATH,
                "This analysis has never been saved, so there is no file to "
                "save it to. Use Save As and choose a location.",
                409,
            )
        # Re-validated rather than trusted: the path was checked when it was
        # set, but the sandbox root can be different now (a fresh launch with
        # another --root), and a path that is no longer inside it must not be
        # written to just because we remembered it.
        target = fsbrowser.resolve_for_write(
            str(state.current_path), root, {".json"}
        )
        _save_document(state.core, target)
        state.current_path = target
        state.mark_saved()
        return ok_response(currentPath=str(target), dirty=state.dirty,
                           metadata=state.core.get_metadata())


@files_bp.post("/file/save-as")
def file_save_as():
    """Write the document to a new path and make that the current one.

    Body: ``{path, overwrite?}``. A file that already exists is not replaced
    unless ``overwrite`` is true: the answer is 409 ``FILE_EXISTS`` and
    nothing is written. The server decides, not the page's folder listing
    (which hides dot-files and stops at 1000 entries); the page asks the user
    on that 409 and repeats the request with ``overwrite: true``.
    """
    payload = _body()
    raw_path = _required_path(payload)
    overwrite = _overwrite_flag(payload.get("overwrite"))
    state = get_state()
    # ``.json`` only, not the whole write allow-list: this endpoint writes the
    # editor's own format, and saving it as ``.xlsx`` would produce a file
    # neither this editor nor Excel could open. The other extensions in
    # ALLOWED_WRITE_EXTENSIONS belong to the export endpoints.
    target = fsbrowser.resolve_for_write(raw_path, _fs_root(), {".json"})

    with state.lock:
        _save_document(state.core, target, replace=overwrite)
        state.current_path = target
        state.mark_saved()
        response = ok_response(currentPath=str(target), dirty=state.dirty,
                               metadata=state.core.get_metadata())
    user_prefs.remember_folder(target.parent)
    return response


def _claim_new_name(target: Path) -> None:
    """Create ``target`` empty, and only if nothing is there (O_EXCL), so that
    two writers cannot both believe they are making a new file. 409
    ``FILE_EXISTS`` when something is. The rename in :func:`_save_document`
    then replaces this placeholder with the finished document."""
    try:
        handle = os.open(
            str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL, _NEW_FILE_MODE
        )
    except FileExistsError as exc:
        raise _file_exists_error(target) from exc
    except OSError as exc:
        raise _write_refused(target, exc) from exc
    os.close(handle)


def _save_document(core: FTACore, target: Path, replace: bool = True) -> None:
    """Serialize ``core`` onto ``target`` atomically.

    Writes a temp file in the target's own directory (so the rename stays on
    one filesystem and cannot fail with EXDEV) and renames it into place.
    Nothing observes a partially written analysis, and a failure leaves the
    previous file exactly as it was.

    ``replace=False`` (a Save As without ``overwrite``) never replaces a file:
    409 ``FILE_EXISTS`` when ``target`` exists, checked before anything is
    written and again, exclusively, at the moment the name is taken, so a file
    that appears in between is not lost either. A plain Save, and a Save As
    with ``overwrite: true``, replace.

    The OS refusing the temp file or the rename -- a read-only folder, a file
    another program holds open, a name too long for the filesystem -- is a
    ``PATH_REJECTED`` (:func:`_write_refused`), not a bare 500.
    """
    if not replace and os.path.lexists(target):
        raise _file_exists_error(target)
    try:
        handle, temp_name = tempfile.mkstemp(
            prefix=".fta_save_", suffix=".tmp", dir=str(target.parent)
        )
    except OSError as exc:
        raise _write_refused(target, exc) from exc
    os.close(handle)
    temp_path = Path(temp_name)
    # save_to_json() records the path it wrote as ``last_saved_file``. Left
    # alone it would point at this temp file, which is about to stop existing
    # -- and a later save_to_json(None) would then write the user's analysis
    # to a deleted temp name.
    previous = getattr(core, "last_saved_file", None)
    claimed = False  # an empty placeholder of ours is standing at ``target``
    try:
        ok, error = core.save_to_json(str(temp_path))
        if not ok:
            raise ApiError(
                INVALID_FIELD,
                "Could not save '%s': %s" % (target.name, error or "unknown error"),
                500,
                {"reason": "write_failed"},
            )
        if not replace:
            _claim_new_name(target)
            claimed = True
        _apply_mode(target, temp_path)
        try:
            os.replace(temp_path, target)
        except OSError as exc:
            raise _write_refused(target, exc) from exc
        claimed = False  # the document stands there now
        core.last_saved_file = str(target)
    except Exception:
        core.last_saved_file = previous
        if claimed:
            _unlink_quietly(target)  # only ever our own empty placeholder
        raise
    finally:
        _unlink_quietly(temp_path)


def _write_refused(target: Path, exc: OSError) -> fsbrowser.PathRejected:
    """The OS refusing to write ``target``, as the sandbox's own refusal.

    The user's recovery is the same as for every path refusal -- choose
    another location -- and the wording mirrors
    ``fsbrowser.resolve_for_open``'s for a file that cannot be read: the
    file's name and the OS reason, never the full path.
    """
    if isinstance(exc, PermissionError):
        return fsbrowser.PathRejected(
            "'%s' cannot be written: permission denied." % target.name,
            reason="unwritable",
            status=403,
        )
    return fsbrowser.PathRejected(
        "'%s' cannot be written (%s)." % (target.name, exc.strerror or type(exc).__name__),
        reason="unwritable",
    )


def _apply_mode(target: Path, temp_path: Path) -> None:
    """Give the replacement file the permissions the user expects.

    Overwriting keeps the existing file's mode; a new file gets the umask
    default instead of mkstemp's 0600. Permission games are never fatal --
    a saved analysis with unexpected bits is better than a failed save.
    """
    try:
        if target.exists():
            shutil.copymode(target, temp_path)
        else:
            os.chmod(temp_path, _NEW_FILE_MODE)
    except OSError:  # pragma: no cover - platform dependent
        pass


def _unlink_quietly(path: Path) -> None:
    """Delete a temp file, ignoring the ways deletion can fail.

    A cleanup failure must never replace the real exception on the way out of
    a ``finally`` block. A temp file that took over a read-only attribute is
    made writable first, because Windows refuses to delete such a file.
    """
    try:
        os.unlink(path)
    except PermissionError:
        try:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            os.unlink(path)
        except OSError:
            pass
    except OSError:
        pass


# ---- exports -------------------------------------------------------------


def _export_json(core: FTACore, path: str) -> Tuple[bool, Optional[str]]:
    """The document as the editor's own JSON, byte-for-byte what Save writes."""
    previous = getattr(core, "last_saved_file", None)
    date = core.date
    try:
        return core.save_to_json(path)
    finally:
        # An export is not a save: the document keeps whatever file it belongs
        # to, and must not start considering this temp file its home. Nor
        # does it keep the date save_to_json fills into an empty one: a GET
        # must not change the document (the download still carries it).
        core.last_saved_file = previous
        core.date = date


def _export_xml(core: FTACore, path: str) -> Tuple[bool, Optional[str]]:
    # From a cleaned copy (excel_events.export_view): the pinned writer puts
    # a control character into the file as is -- a download no XML parser
    # accepts -- and raises on a non-string type or notes. The root and the gates
    # carry the headline's marks, as the Excel FTA sheet does.
    return export_xml(core, path)


def _export_xlsx(core: FTACore, path: str, sig_figs: int = DEFAULT_SIG_FIGS
                 ) -> Tuple[bool, Optional[str]]:
    return export_xlsx(core, path, sig_figs=sig_figs)


#: format -> (suffix, MIME type, writer). Also the allow-list: the ``<fmt>``
#: in the URL is looked up here and nothing else is served, so the path
#: segment never reaches a filename or a MIME type unchecked.
EXPORTS: Dict[str, Tuple[str, str, Callable[[FTACore, str], Tuple[bool, Optional[str]]]]] = {
    "json": (".json", "application/json", _export_json),
    "xml": (".xml", "application/xml", _export_xml),
    "xlsx": (".xlsx", XLSX_MIME, _export_xlsx),
}


def _openpyxl_available() -> bool:
    """Whether ``openpyxl`` can be imported *right now*.

    Re-probed per request rather than read from ``AppState.excel_export``, for
    the reason routes/render.py re-probes Graphviz: the startup flag is a
    snapshot, and the only honest answer is about the run that is happening.
    The probe is the same ``find_spec`` call ``state._probe_excel_export``
    uses -- including catching the ValueError a broken or stubbed installation
    raises -- so ``capabilities.excelExport`` and this endpoint cannot
    disagree about the same machine.
    """
    try:
        return importlib.util.find_spec("openpyxl") is not None
    except (ImportError, ValueError):
        return False


def _openpyxl_import_failed(error: Optional[str]) -> bool:
    """Whether an xlsx exporter error says openpyxl could not be *imported*.

    Not merely that it mentions openpyxl: ``excel_events`` reports every
    failure while adding its sheets as "... (openpyxl): <reason>", and a
    reason such as a control character openpyxl refuses in a cell is a
    problem in the document, not a missing package.
    """
    text = error or ""
    return "openpyxl" in text and ("No module named" in text or "import" in text.lower())


def _excel_unavailable() -> ApiError:
    return ApiError(
        EXPORT_UNAVAILABLE,
        EXCEL_MISSING_MESSAGE,
        503,
        {"format": "xlsx", "package": "openpyxl", "install": "pip install openpyxl"},
    )


@files_bp.get("/export/<fmt>")
def export_document(fmt: str):
    """Download the current document as JSON, XML or XLSX.

    The file is built in a temp directory, read back, and deleted before the
    response is sent, so nothing survives the request on any path -- including
    the failure paths, where a half-written export would otherwise pile up.
    """
    key = (fmt or "").strip().lower()
    if key not in EXPORTS:
        raise ApiError(
            INVALID_FIELD,
            "Unsupported export format '%s'; expected one of %s."
            % (fmt, ", ".join(sorted(EXPORTS))),
            404,
            {"field": "format", "value": fmt},
        )
    suffix, mimetype, writer = EXPORTS[key]

    if key == "xlsx" and not _openpyxl_available():
        raise _excel_unavailable()

    state = get_state()
    handle, temp_name = tempfile.mkstemp(prefix="fta_export_", suffix=suffix)
    os.close(handle)
    temp_path = Path(temp_name)
    try:
        with state.lock:
            # Under the lock for the whole write: every exporter walks the
            # live tree, so a concurrent edit mid-walk would produce a file
            # describing a document that never existed.
            if key == "xlsx":
                # ?sigFigs= (clamped to 1..6) sets the sheets' number formats.
                ok, error = writer(state.core, str(temp_path),
                                   clamp_sig_figs(request.args.get("sigFigs")))
            else:
                ok, error = writer(state.core, str(temp_path))
            download_name = fsbrowser.safe_download_name(
                _document_stem(state), suffix
            )
        if not ok:
            if key == "xlsx" and _openpyxl_import_failed(error):
                # openpyxl was importable a moment ago but failed on use: a
                # broken install, or a stub left by a test. Same remedy, so
                # the same actionable message rather than the raw exception.
                raise _excel_unavailable()
            raise ApiError(
                EXPORT_UNAVAILABLE,
                "Could not build the %s export: %s"
                % (key.upper(), error or "unknown error"),
                500,
                # reason: tells i18n this is not the missing-openpyxl case,
                # whose text the bare code carries.
                {"format": key, "reason": "build_failed"},
            )
        data = temp_path.read_bytes()
    finally:
        _unlink_quietly(temp_path)

    return send_file(
        io.BytesIO(data),
        mimetype=mimetype,
        as_attachment=True,
        download_name=download_name,
        max_age=0,
    )


def _document_stem(state) -> str:
    """Filename stem for a download: the open file's name, else the title."""
    if state.current_path is not None:
        return Path(state.current_path).stem
    return state.core.title or "fta_export"


# ---- import --------------------------------------------------------------


def _uploaded_file():
    """The uploaded part, whatever the frontend called it."""
    for field in UPLOAD_FIELDS:
        found = request.files.get(field)
        if found is not None:
            return found
    for found in request.files.values():  # a single part under another name
        return found
    raise ApiError(
        INVALID_FIELD,
        "No file was uploaded. Send the analysis as multipart/form-data with "
        "the JSON file in a 'file' part.",
        400,
        {"field": "file"},
    )


@files_bp.post("/import/json")
def import_json():
    """Replace the document with an uploaded JSON file.

    The upload is written to a temp file outside the sandbox and loaded with
    the same loader ``/api/file/open`` uses, so an imported file gets the same
    legacy-format and encoding handling as one opened from disk. The client's
    filename never becomes a path -- the temp name is generated here -- so it
    is checked only for a plainly wrong extension, and an extension-less part
    (a browser ``Blob`` arrives as ``blob``) is accepted and judged on its
    contents.

    A form field ``force=true`` beside the file says to discard unsaved
    changes; without it they are refused with 409 ``UNSAVED_CHANGES``.
    """
    upload = _uploaded_file()
    force = _form_force_flag()
    filename = upload.filename or ""
    suffix = Path(filename).suffix.lower()
    if suffix and suffix not in {ext.lower() for ext in ALLOWED_OPEN_EXTENSIONS}:
        raise fsbrowser.PathRejected(
            "'%s' cannot be imported: only %s files are allowed."
            % (filename, ", ".join(sorted(ALLOWED_OPEN_EXTENSIONS))),
            reason="extension",
        )

    state = get_state()
    handle, temp_name = tempfile.mkstemp(prefix="fta_import_", suffix=".json")
    os.close(handle)
    temp_path = Path(temp_name)
    try:
        upload.save(str(temp_path))
        size = temp_path.stat().st_size
        if size > MAX_UPLOAD_BYTES:
            # Belt and braces: Flask's MAX_CONTENT_LENGTH normally rejects the
            # request before it reaches here, but that is app configuration
            # and this blueprint should be safe wherever it is mounted.
            raise ApiError(
                PAYLOAD_TOO_LARGE,
                "The uploaded file is %.1f MB, over the %.0f MB limit."
                % (size / 1048576.0, MAX_UPLOAD_BYTES / 1048576.0),
                413,
                {"limitBytes": MAX_UPLOAD_BYTES},
            )

        loaded = WebCore()
        ok, error = loaded.load_from_json(str(temp_path))
        if not ok:
            raise ApiError(
                INVALID_JSON,
                "'%s' could not be read as an FTA analysis: %s"
                % (filename or "the uploaded file", error or "unrecognised format"),
                400,
                {"reason": "load_failed"},
            )
    finally:
        _unlink_quietly(temp_path)

    # load_from_json() points last_saved_file at the file it read -- here, the
    # temp file deleted a line ago. Cleared so that nothing can later write
    # the user's analysis into /tmp.
    loaded.last_saved_file = None
    _refuse_too_deep(loaded, filename or "the uploaded file")

    with state.lock:
        # No current path (the bytes came from the browser, not from a file
        # this server can write to) and therefore dirty: the work exists only
        # in memory until the user picks a location with Save As.
        _refuse_unsaved(state, force)
        _install_document(state, loaded, None, dirty=True)
        return ok_response(warnings=_load_warnings(loaded), **_document_payload(state))


# ---- the recovery copy ------------------------------------------------------
#
# recovery.py keeps a copy of the document while it has unsaved changes and
# says which copies were left by an editor that ended without saving. These
# three endpoints are how the page offers one back. An id here is a name from
# the server's own listing (``recovery.abandoned``), exactly as an example's
# name is: it is looked up, never joined onto a path.


@files_bp.get("/recovery")
def recovery_list():
    """Unsaved work left by a session that did not end cleanly:
    ``copies: [{id, title, savedAt, originalPath}]``, newest first. Empty in
    the usual case. ``originalPath`` is where that document had been opened
    from (null for one never saved); it is shown, never written to."""
    return ok_response(copies=recovery.listing())


def _recovery_copy(payload: Dict[str, Any]) -> Dict[str, Any]:
    """The listed copy ``payload["id"]`` names; 400 / 404 otherwise."""
    copy_id = payload.get("id")
    if not isinstance(copy_id, str) or not copy_id:
        raise ApiError(INVALID_FIELD, "'id' is required.", 400, {"field": "id"})
    found = recovery.abandoned().get(copy_id)
    if found is None:
        # Never echoed back: the value may be a path somebody hoped to read.
        raise ApiError(INVALID_FIELD, "There is no recovery copy with that id.", 404,
                       {"field": "id"})
    return found


@files_bp.post("/recovery/restore")
def recovery_restore():
    """Open a recovery copy. Body: ``{id, force?}``.

    The copy opens as an **untitled, modified** document: ``currentPath`` is
    null and ``dirty`` true, so Save goes to Save As and the user chooses
    where it goes. It is never written over the file the work was opened
    from; that file may be newer, or somebody else's by now. The answer
    carries ``restoredFrom: {title, savedAt, originalPath}`` for the page's
    message.

    Like every request that replaces the document it answers 409
    ``UNSAVED_CHANGES`` over unsaved work unless ``force`` is true. The copy
    is removed once it has been opened; from then on the restored document
    is this session's unsaved work and has a recovery copy of its own.
    """
    payload = _body()
    force = _force_flag(payload.get("force"))
    found = _recovery_copy(payload)
    source = found["path"]

    loaded = WebCore()
    ok, error = loaded.load_from_json(str(source))
    if not ok:
        raise ApiError(
            INVALID_JSON,
            "The recovery copy could not be read as an FTA analysis: %s"
            % (error or "unrecognised format"),
            400,
            {"reason": "load_failed"},
        )
    # load_from_json() remembers the file it read; nothing may later write
    # the analysis back into the recovery folder as if it were its home.
    loaded.last_saved_file = None
    _refuse_too_deep(loaded, "the recovery copy")

    state = get_state()
    with state.lock:
        _refuse_unsaved(state, force)
        _install_document(state, loaded, None, dirty=True)
        response = ok_response(
            restoredFrom={key: found[key] for key in ("title", "savedAt", "originalPath")},
            warnings=_load_warnings(loaded),
            **_document_payload(state),
        )
    # Outside the lock (recovery.flush takes it itself): this session's own
    # copy first, and only then the one it was read from, so the work is on
    # disk at every moment in between.
    if recovery.flush() or recovery.session_id() is None:
        recovery.discard(found["id"])
    return response


@files_bp.post("/recovery/discard")
def recovery_discard():
    """Remove a recovery copy. Body: ``{id}``. ``discarded`` says whether it
    was there; an id that is not in the listing is 404 and removes nothing."""
    found = _recovery_copy(_body())
    return ok_response(discarded=recovery.discard(found["id"]))
