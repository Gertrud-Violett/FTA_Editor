"""
The filesystem sandbox for the fta_web file endpoints.

WHY THIS MODULE EXISTS
======================
``security.py`` decides *who* may call the API: a per-launch token plus
Origin/Host pinning, which together stop a foreign web page from driving the
editor. This module decides *what* a caller who got that far may touch. The
two are independent on purpose. The token check is the outer wall; if it ever
fails -- a token leaked through a screenshot, a future endpoint mounted
outside ``/api``, a user who pasted the bootstrap URL into a chat window --
the only thing standing between an attacker and ``~/.ssh/id_rsa`` is this
file. So every path arriving from the client is treated as hostile, and
nothing here trusts a check performed by the caller.

THE RULES, AND WHY EACH ONE IS NOT REDUNDANT
============================================
Applied in this order by :func:`resolve_in_root`:

1. **It must be a string, non-empty, and free of NUL bytes.**
   A NUL is not a theoretical concern: C's path APIs terminate at it, so
   ``"/root/ok.json\\x00.png"`` can pass a naive suffix check in Python and
   then open ``/root/ok.json`` in the C layer underneath. Python's own
   ``open()`` raises ValueError on embedded NULs, but the rejection belongs
   here, where it is a documented 400 instead of an accidental 500.

2. **No ``..`` component**, checked on the raw string against both separators.
   Step 4 already makes traversal harmless, so this is belt and braces -- but
   it is also the only step that can distinguish "you tried to climb out" from
   "that path is simply elsewhere", and the user deserves the accurate
   message.

3. **A relative path is joined to the root, never to the process CWD.**
   (A leading ``~`` -- ``~`` or ``~/x``, as typed into the picker's path
   box -- is expanded to the home folder first. It is then an absolute path
   like any other and step 4 confines it.)
   ``Path("sub/x.json").resolve()`` silently resolves against whatever
   directory the server happens to have been started in, which is not a
   sandbox at all. Joining to the root makes a relative path mean what the
   client obviously intended. An absolute path is left alone and lands in
   step 4.

4. **Resolve first, then check containment.** This is the load-bearing step
   and the order matters. ``Path.resolve()`` follows symlinks, so a symlink
   *inside* the root that points outside it is resolved to its real target
   before containment is tested, and is therefore rejected. Checking
   containment on the unresolved path -- or resolving only the parent, or
   comparing string prefixes -- lets exactly that trick through. The root is
   resolved too, or a symlinked root (``/tmp`` on macOS, a pytest ``tmp_path``
   under ``/private/var``) would reject every path inside itself.

5. **Extension allow-list.** ``ALLOWED_OPEN_EXTENSIONS`` on the way in,
   ``ALLOWED_WRITE_EXTENSIONS`` on the way out. Confinement alone would still
   let a caller read ``~/.aws/credentials`` if it happened to live under the
   root, and let it overwrite ``~/.bashrc`` with JSON.

WHAT ERROR MESSAGES MAY SAY
===========================
Never the resolved path, and never anything about the filesystem outside the
root. Reporting "``/home/u/link`` -> ``/etc/shadow`` is outside the root"
would turn this sandbox into an oracle for probing the host: a rejected symlink
would report where it points, and a rejected absolute path would confirm what
does or does not exist. Messages therefore name only the *root* (which the
client already knows -- it is in ``/api/fs/home``) and a basename the caller
supplied. The machine-readable ``reason`` says which rule fired.

This module is deliberately Flask-free, mirroring ``rendering.py``: it raises
:class:`PathRejected` and ``routes/files.py`` translates that into the API's
``PATH_REJECTED`` envelope. That keeps the security core unit-testable without
a request context.
"""
from __future__ import annotations

import os
import re
from stat import S_ISDIR, S_ISREG
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set

try:  # normal package import: ``import fta_web.fsbrowser``
    from . import config, runtime_paths
except ImportError:  # fallback: ``fta_web/`` itself is on sys.path
    import config  # type: ignore[no-redef]
    import runtime_paths  # type: ignore[no-redef]

# ---- knobs ---------------------------------------------------------------

#: Cap on a single file opened from disk. The same number as the HTTP upload
#: limit: a 2 GB "tree" is a memory exhaustion of the process holding the
#: user's unsaved work whether it arrives by POST or by path.
MAX_OPEN_BYTES = config.MAX_UPLOAD_BYTES

#: Cap on entries returned per kind by :func:`list_directory`. A picker
#: pointed at a 200k-file Downloads folder should not build a 200 MB JSON
#: response; the payload says ``truncated`` when it happens so the frontend
#: can tell the user rather than quietly showing a partial folder.
MAX_LIST_ENTRIES = 1000

#: Splits a client path on both separators, so a Windows-style ``..\\..``
#: is caught by the traversal check on POSIX too (where ``PurePath`` would
#: treat the whole thing as one filename).
_SEPARATORS = re.compile(r"[\\/]+")


# ---- errors --------------------------------------------------------------


class PathRejected(ValueError):
    """A client-supplied path did not survive the sandbox checks.

    ``reason`` is a stable machine-readable discriminator surfaced in the API
    error detail; ``status`` is the HTTP status the route should use (400 for
    a malformed or out-of-bounds path, 404 for a legal path that is not there,
    403 for one the OS will not let us read, 413 for one that is too big).

    ``detail`` holds further fields for the API error detail (beside
    ``reason``). Like the message, it may say nothing about the filesystem
    outside the root.
    """

    reason = "rejected"
    status = 400

    def __init__(self, message: str, reason: Optional[str] = None,
                 status: Optional[int] = None,
                 detail: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        if reason is not None:
            self.reason = reason
        if status is not None:
            self.status = status
        self.detail: Dict[str, Any] = dict(detail or {})


def relaunch_with_root() -> str:
    """The command that starts the editor on another folder, with
    ``<folder>`` for the user to fill in: the packaged app's own file name,
    or the command for a source checkout (``runtime_paths.launch_command``).
    """
    return '%s --root "<folder>"' % runtime_paths.launch_command()


def outside_root(root: Path) -> PathRejected:
    """The refusal of a path outside the sandbox root.

    The root is a security boundary and stays one: nothing here widens it.
    But "Relaunch with --root" told a user of the packaged app nothing they
    could act on, so the refusal now carries the command to type. It names
    the root (which the client knows from ``/api/fs/home``) and the app's own
    command, and nothing about the path that was refused.
    """
    command = relaunch_with_root()
    return PathRejected(
        "That path is outside %s, which is the only folder this editor may "
        "read or write. To work in another folder or on another drive, close "
        "the editor and start it with that folder as its root: %s"
        % (root, command),
        reason="outside_root",
        detail={"root": str(root), "relaunch": command},
    )


# ---- the root ------------------------------------------------------------


def resolve_root(root: Any) -> Path:
    """The sandbox root, resolved once.

    Resolved rather than used as given because every containment test below
    compares against it: a symlinked root that was not resolved would reject
    every path inside itself.
    """
    try:
        resolved = Path(root).expanduser().resolve()
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        raise PathRejected(
            "The file sandbox root is not usable (%s). Restart the editor with "
            "a valid --root." % exc,
            reason="root_unavailable",
            status=500,
        ) from exc
    if not resolved.is_dir():
        raise PathRejected(
            "The file sandbox root %s is not a directory. Restart the editor "
            "with a valid --root." % resolved,
            reason="root_unavailable",
            status=500,
        )
    return resolved


def is_within(root: Path, candidate: Path) -> bool:
    """True if ``candidate`` is ``root`` or lives underneath it.

    Purely lexical, which is correct *only* because both arguments are already
    resolved -- see rule 4 in the module docstring. On a case-insensitive
    filesystem a differently-cased path fails this test and is rejected; that
    is the safe direction to be wrong in.
    """
    if candidate == root:
        return True
    try:
        candidate.relative_to(root)
        return True
    except ValueError:
        return False


# ---- folders that are the editor's own ----------------------------------------
#
# The per-user folder (~/.fta_editor: the saved AI key, the page preferences,
# the recovery copies of recovery.py) is in the home directory -- which is the
# default root. So "outside the root" cannot keep the file endpoints away from
# it. It is kept away by name instead: a folder registered here is refused by
# resolve_in_root wherever the root is, for reading, writing and listing.
# Otherwise the credentials file could be opened as an analysis (the key would
# travel in the response and into the next Save) or overwritten by a Save As.
# The app's own reads and writes there (user_prefs, ai_bridge, recovery) never
# go through this module.

_reserved: List[Any] = []


def reserve(folder: Any) -> None:
    """Keep ``folder`` (a path, or a function returning one, asked at each
    check) out of reach of every client path."""
    if folder not in _reserved:
        _reserved.append(folder)


def _fold(path: Path) -> Path:
    """``path`` in the form names are compared in: lower case on Windows,
    where ``C:\\Users\\X\\.FTA_EDITOR`` is the same folder as ``.fta_editor``
    (``os.path.normcase``; it changes nothing on POSIX)."""
    return Path(os.path.normcase(str(path)))


def _is_reserved(resolved: Path) -> bool:
    """Whether ``resolved`` (already resolved, symlinks followed) is a
    reserved folder or lies inside one. A reserved *file* (an entry that is a
    function returning a file path) is matched the same way: equal to it."""
    target = _fold(resolved)
    for entry in _reserved:
        try:
            folder = Path(entry() if callable(entry) else entry).resolve()
        except (OSError, RuntimeError, TypeError, ValueError):
            continue
        if is_within(_fold(folder), target):
            return True
    return False


#: How many entries of a reserved folder are looked at when asking whether a
#: file is another name for one of them (the folder holds a handful).
_MAX_IDENTITY_SCAN = 500


def _identity(info: "os.stat_result") -> Optional[tuple]:
    """(device, inode) of a stat result, or None when the file system does
    not give a usable one (an inode of 0)."""
    if not info.st_ino:
        return None
    return (info.st_dev, info.st_ino)


def _is_link_to_reserved(resolved: Path) -> bool:
    """Whether ``resolved`` is a *hard link* to a file that is the editor's
    own: another name for the same file, which the name-based check cannot
    see (a symlink is followed by ``resolve``; a hard link has no target to
    follow). The file is compared by identity with every reserved file and
    with the files directly inside every reserved folder.

    Cheap in the normal case: a file with one name (``st_nlink == 1``) cannot
    be a second name of anything, so it is one ``stat`` and nothing else.
    A target that does not exist (a new file to write) is not a link.
    """
    try:
        info = os.stat(resolved)
    except (OSError, ValueError):
        return False
    if not S_ISREG(info.st_mode) or info.st_nlink == 1:
        return False
    wanted = _identity(info)
    if wanted is None:
        return False
    for entry in _reserved:
        try:
            place = Path(entry() if callable(entry) else entry)
            place_info = os.stat(place)
            if S_ISREG(place_info.st_mode):
                if _identity(place_info) == wanted:
                    return True
            elif S_ISDIR(place_info.st_mode):
                with os.scandir(place) as entries:
                    for count, child in enumerate(entries):
                        if count >= _MAX_IDENTITY_SCAN:
                            break
                        # os.stat, not child.stat(): on Windows the entry's
                        # own stat has no inode.
                        child_info = os.stat(child.path)
                        if S_ISREG(child_info.st_mode) and _identity(child_info) == wanted:
                            return True
        except (OSError, RuntimeError, TypeError, ValueError):
            continue  # not there (yet), not readable: nothing to compare with
    return False


# ---- the core check ------------------------------------------------------


def resolve_in_root(raw: Any, root: Path) -> Path:
    """Validate a client path and return it resolved inside ``root``.

    Rules 1-4 of the module docstring, in order. Existence is not required and
    not checked: this is also the entry point for "where should I write?".

    Raises:
        PathRejected: on any malformed or escaping path.
    """
    # Rule 1: shape.
    if isinstance(raw, Path):
        raw = str(raw)
    if not isinstance(raw, str):
        raise PathRejected("A file path must be a string.", reason="not_a_string")
    if "\x00" in raw:
        # Never echo the value back; it is hostile by construction.
        raise PathRejected(
            "A file path may not contain a NUL byte.", reason="nul_byte"
        )
    text = raw.strip()
    if not text:
        raise PathRejected("A file path is required.", reason="empty")

    # Rule 2: no traversal segments, on either separator.
    if any(part == ".." for part in _SEPARATORS.split(text)):
        raise PathRejected(
            "A file path may not contain '..'. Paths are confined to %s."
            % root,
            reason="traversal",
        )

    # "~" and "~/x" name the home folder, as a shell or a file manager's
    # address bar reads them. Only the bare forms: "~name" stays a file name.
    # Nothing is granted by this: rule 4 confines the expanded path exactly
    # as it does one typed out in full.
    if text == "~" or text[:2] in ("~/", "~\\"):
        try:
            text = str(Path.home() / text[2:].lstrip("/\\"))
        except (RuntimeError, OSError) as exc:  # no home directory is known
            raise PathRejected(
                "That path could not be resolved.", reason="unresolvable"
            ) from exc

    # Rule 3: relative means relative to the root, never to the server's CWD.
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = root / candidate

    # Windows only (on POSIX ':' is an ordinary filename character):
    if os.name == "nt":
        # 3a. A different drive or share is outside the root, and is refused
        # lexically, *before* resolve(): resolving a UNC path opens it -- an
        # SMB connection and NTLM handshake to whatever host the client named.
        # Device-namespace forms (\\?\, \\.\) land here too: they are never
        # how the picker names a file.
        if candidate.drive.lower() != root.drive.lower():
            raise outside_root(root)
        # 3b. No NTFS alternate data streams: 'notes.txt:x.json' passes a
        # '.json' allow-list but names a hidden stream of notes.txt.
        if ":" in str(candidate)[len(candidate.drive):]:
            raise PathRejected(
                "A file name may not contain ':'.", reason="stream"
            )

    # Rule 4: resolve (following symlinks), then confine.
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        # A symlink loop, a path longer than PATH_MAX, or a filename the
        # platform refuses to encode. Nothing about the target is disclosed.
        raise PathRejected(
            "That path could not be resolved.", reason="unresolvable"
        ) from exc
    if not is_within(root, resolved):
        raise outside_root(root)
    if _is_reserved(resolved) or _is_link_to_reserved(resolved):
        raise PathRejected(
            "That folder is where the editor keeps its own files (settings, "
            "the saved AI key and recovery copies); analyses cannot be opened "
            "from it or saved into it. Choose another location.",
            reason="reserved",
        )
    return resolved


def require_extension(path: Path, allowed: Iterable[str], action: str) -> Path:
    """Rule 5: the file's suffix must be in the allow-list."""
    permitted: Set[str] = {str(ext).lower() for ext in allowed}
    if path.suffix.lower() not in permitted:
        raise PathRejected(
            "'%s' cannot be %s: only %s files are allowed."
            % (path.name, action, ", ".join(sorted(permitted))),
            reason="extension",
        )
    return path


# ---- the three things routes actually ask for ----------------------------


def resolve_for_open(raw: Any, root: Path) -> Path:
    """A path that may be read as a document. Must exist and be a real file."""
    resolved = resolve_in_root(raw, root)
    require_extension(resolved, config.ALLOWED_OPEN_EXTENSIONS, "opened")

    try:
        stat = resolved.stat()
    except FileNotFoundError as exc:
        raise PathRejected(
            "'%s' does not exist." % resolved.name, reason="not_found", status=404
        ) from exc
    except PermissionError as exc:
        raise PathRejected(
            "'%s' cannot be read: permission denied." % resolved.name,
            reason="unreadable",
            status=403,
        ) from exc
    except OSError as exc:
        raise PathRejected(
            "'%s' cannot be read (%s)." % (resolved.name, exc.strerror or exc),
            reason="unreadable",
            status=400,
        ) from exc

    if not resolved.is_file():
        # Directories, but also FIFOs and device nodes: reading /dev/zero
        # would hang the single process that holds the user's unsaved work.
        raise PathRejected(
            "'%s' is not a file." % resolved.name, reason="not_a_file"
        )
    if stat.st_size > MAX_OPEN_BYTES:
        raise PathRejected(
            "'%s' is %.1f MB, over the %.0f MB limit for one analysis."
            % (resolved.name, stat.st_size / 1048576.0, MAX_OPEN_BYTES / 1048576.0),
            reason="too_large",
            status=413,
        )
    return resolved


def resolve_for_write(raw: Any, root: Path,
                      allowed: Optional[Iterable[str]] = None) -> Path:
    """A path that may be written to.

    The parent directory must already exist inside the sandbox. Creating it
    would mean a hostile path could scatter directories through the user's
    files, and a typo would silently save into a folder that only looks right.
    """
    resolved = resolve_in_root(raw, root)
    require_extension(
        resolved,
        config.ALLOWED_WRITE_EXTENSIONS if allowed is None else allowed,
        "written",
    )

    # os.path.isdir, not Path.is_dir: the latter raises for a name longer
    # than the filesystem allows (ENAMETOOLONG), which would be a bare 500. Such
    # a name is refused when the write itself fails (routes/files.py).
    if os.path.isdir(resolved):
        raise PathRejected(
            "'%s' is a folder." % resolved.name, reason="not_a_file"
        )
    parent = resolved.parent
    if not is_within(root, parent):  # pragma: no cover - implied by resolve_in_root
        raise PathRejected(
            "That path is outside %s." % root, reason="outside_root"
        )
    if not os.path.isdir(parent):
        raise PathRejected(
            "The folder for '%s' does not exist. Create it first, or choose "
            "another location." % resolved.name,
            reason="parent_missing",
            status=404,
        )
    return resolved


def parse_list_extensions(raw: Any) -> Optional[set]:
    """The ``ext`` query parameter of ``/api/fs/list`` as a set, or None.

    ``raw`` is a comma-separated list such as ``".csv,.xlsx"`` (the leading
    dot is optional, case is ignored). None or blank means "the default"
    (``ALLOWED_OPEN_EXTENSIONS``). Anything outside ``LISTABLE_EXTENSIONS``
    raises ``ValueError`` naming it -- the parameter narrows or widens the
    listing within a fixed allow-list, it cannot make the picker enumerate
    arbitrary file types.
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    allowed = {ext.lower() for ext in config.LISTABLE_EXTENSIONS}
    out = set()
    for part in str(raw).split(","):
        ext = part.strip().lower()
        if not ext:
            continue
        if not ext.startswith("."):
            ext = "." + ext
        if ext not in allowed:
            raise ValueError(
                "Extension '%s' cannot be listed; expected any of %s."
                % (part.strip(), ", ".join(sorted(allowed)))
            )
        out.add(ext)
    return out or None


def list_directory(raw: Any, root: Path,
                   extensions: Optional[set] = None) -> Dict[str, Any]:
    """One directory's contents, as the file picker wants them.

    ``extensions`` (from :func:`parse_list_extensions`) replaces the default
    ``ALLOWED_OPEN_EXTENSIONS`` filter when given.

    ``raw`` may be None or empty, meaning the root itself. Returns
    ``{path, parent, dirs, files, truncated}`` with absolute paths; ``parent``
    is None at the root, so the picker can never offer a way out of it.

    Entries excluded, all deliberately:

    * dotfiles -- a home directory is mostly ``.config``/``.ssh``/``.aws``
      noise, and not listing them keeps the picker from advertising them. They
      are not *blocked*: a user who types the path may still open a
      ``.hidden.json``, which is the correct trade (this hides clutter, it is
      not an access control).
    * files whose extension is not openable -- the picker exists to choose a
      document, and listing the rest would leak the shape of the user's
      folders for no benefit.
    * symlinks leaving the root -- skipped rather than shown-and-then-refused,
      so the listing cannot be used to probe for the existence of files
      outside the sandbox.
    * anything that fails to stat (a broken symlink, a race with a deletion).
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        target = root
    else:
        target = resolve_in_root(raw, root)
    # os.path.isdir/exists never raise (Path.is_dir/exists do, for a name
    # longer than the filesystem allows -- a bare 500).
    if not os.path.isdir(target):
        raise PathRejected(
            "'%s' is not a folder." % target.name, reason="not_a_directory",
            status=404 if not os.path.exists(target) else 400,
        )

    dirs: List[Dict[str, Any]] = []
    files: List[Dict[str, Any]] = []
    truncated = False
    openable = {ext.lower() for ext in (extensions or config.ALLOWED_OPEN_EXTENSIONS)}

    try:
        with os.scandir(target) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                try:
                    # A link (a symlink, or a junction on Windows) is the
                    # only way a child of a resolved, contained directory can
                    # point outside the root, so pay for the extra resolve
                    # only when there is one.
                    if entry.is_symlink() or _is_reparse_point(entry):
                        real = Path(entry.path).resolve()
                        if not is_within(root, real):
                            continue
                    if entry.is_dir():
                        if len(dirs) >= MAX_LIST_ENTRIES:
                            truncated = True
                            continue
                        dirs.append({"name": entry.name, "path": entry.path})
                        continue
                    if not entry.is_file():
                        continue  # FIFO, socket, device node
                    if Path(entry.name).suffix.lower() not in openable:
                        continue
                    if len(files) >= MAX_LIST_ENTRIES:
                        truncated = True
                        continue
                    stat = entry.stat()
                    files.append(
                        {
                            "name": entry.name,
                            "path": entry.path,
                            "size": stat.st_size,
                            "modified": _isoformat(stat.st_mtime),
                        }
                    )
                except (OSError, RuntimeError):
                    # A broken symlink, or one that vanished mid-listing; and
                    # a symlink loop, for which Path.resolve() raises
                    # RuntimeError up to Python 3.12 (not OSError).
                    continue
    except PermissionError as exc:
        raise PathRejected(
            "'%s' cannot be listed: permission denied." % target.name,
            reason="unreadable",
            status=403,
        ) from exc
    except OSError as exc:
        raise PathRejected(
            "'%s' cannot be listed (%s)." % (target.name, exc.strerror or exc),
            reason="unreadable",
        ) from exc

    dirs.sort(key=lambda item: item["name"].lower())
    files.sort(key=lambda item: item["name"].lower())

    return {
        "path": str(target),
        # None at the root: the picker gets no "up" affordance that would take
        # it out of the sandbox, and does not have to know where to stop.
        "parent": None if target == root else str(target.parent),
        "dirs": dirs,
        "files": files,
        "truncated": truncated,
    }


def _is_reparse_point(entry: "os.DirEntry") -> bool:
    """Whether a Windows entry is a junction or another reparse point.

    ``DirEntry.is_symlink()`` is false for a junction, which leads out of a
    folder as a symlink does. Elsewhere the attribute does not exist.
    """
    try:
        attributes = entry.stat(follow_symlinks=False).st_file_attributes
    except (AttributeError, OSError):
        return False
    return bool(attributes & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT


def _isoformat(timestamp: float) -> Optional[str]:
    """Local-time ISO 8601 to the second, or None for an unrepresentable stamp."""
    try:
        return datetime.fromtimestamp(timestamp).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):  # pragma: no cover - platform
        return None


# ---- download names ------------------------------------------------------

#: Anything that must not reach a ``Content-Disposition`` filename: path
#: separators (a download named ``../../x`` is a client-side traversal),
#: control characters (which could split the header on a lax client) and
#: lone surrogates (a title can hold one; it cannot be encoded, and the
#: header build raised -- a 500 for an export that had been written).
_UNSAFE_NAME_CHARS = re.compile("[\\\\/\x00-\x1f\x7f\ud800-\udfff]+")

#: Filesystems stop caring long before this; the cap just keeps a pathological
#: title out of a response header.
MAX_DOWNLOAD_NAME = 100


def safe_download_name(stem: Any, suffix: str, fallback: str = "fta_export") -> str:
    """A ``<stem><suffix>`` filename that is safe to put in a response header.

    The stem comes from the open document's filename or title, both of which
    are user data that has been nowhere near this module's checks. Non-ASCII
    is preserved -- Flask encodes it per RFC 6266 -- because mangling a
    Japanese title into underscores would be its own kind of wrong.
    """
    text = "" if stem is None else str(stem)
    text = _UNSAFE_NAME_CHARS.sub("_", text).strip().strip(".")
    text = text[:MAX_DOWNLOAD_NAME].strip()
    return (text or fallback) + suffix
