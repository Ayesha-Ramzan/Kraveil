"""Backup and restore of the owner's settings, routines and assistant memory.

One zip file holds exactly four members: ``settings.json``, ``routines.json``,
``jobs.json`` (reminders and timers) and ``memory.json``, plus a
``manifest.json`` with a format version and checksums. Nothing else is ever
read into it.

**Secrets never travel.** ``api_keys.json`` and ``phones.json`` (pairing
tokens) are never opened. Key-like fields inside ``settings.json`` are stripped
on export, and on import they are stripped *again* from the file and the
current machine's values put back, so a crafted backup can neither plant a key
nor wipe one. The backup carries no authority over credentials.

**Import replaces, so it asks.** :func:`inspect_backup` validates everything
(version, checksums, member names, JSON shape, sizes) before anything on disk
is touched. :func:`apply_backup` then asks through ``safety.enforce`` with an
``owner_only`` DESTRUCTIVE card: auto-approve and "Always" rules can never
answer it, and with no confirmer, a timeout or a decline it denies.

**Apply is all-or-nothing.** The current files are copied to
``STATE_DIR/backups/pre-import-<ts>/``, the new content is staged next to each
target, then swapped in with ``os.replace``. If any step fails the originals
are written back byte for byte.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import audit, config, safety
from .safety import Danger, Verdict

FORMAT = "kraveil-backup"
VERSION = 1
MANIFEST = "manifest.json"
MEMBERS = ("settings.json", "routines.json", "jobs.json", "memory.json")
# A hand-written backup bomb must not be able to exhaust memory: real files are
# a few KB. Checked against the zip header and again while reading.
MAX_MEMBER_BYTES = 8 * 1024 * 1024


class BackupError(Exception):
    """The backup file is unusable, or the import was refused. Nothing changed."""


class BackupDenied(BackupError):
    """The owner (or the absence of one) said no."""


# ---------------------------------------------------------------------------
# Secrets
# ---------------------------------------------------------------------------

_KEYLIKE = re.compile(
    r"(api[_-]?key|apikey|secret|token|passw|passphrase|credential|private[_-]?key"
    r"|authorization|cookie|(^|[_-])key$)",
    re.IGNORECASE,
)


def _is_keylike(name: Any, value: Any) -> bool:
    lowered = str(name).lower()
    if lowered in audit._REDACT_KEYS:
        return True
    # `history_token_budget: 60000` is a setting, not a credential: a numeric
    # field with "token" in its name must survive the round trip.
    if isinstance(value, (bool, int, float)) or value is None:
        return False
    return bool(_KEYLIKE.search(lowered))


def strip_secrets(data: Any) -> Any:
    """Copy of ``data`` without any key-like field (removed, not masked)."""
    if isinstance(data, dict):
        return {k: strip_secrets(v) for k, v in data.items() if not _is_keylike(k, v)}
    if isinstance(data, list):
        return [strip_secrets(v) for v in data]
    return data


def _keylike_entries(data: Any, path: tuple = ()) -> list[tuple[tuple, Any]]:
    out: list[tuple[tuple, Any]] = []
    if isinstance(data, dict):
        for key, value in data.items():
            if _is_keylike(key, value):
                out.append((path + (key,), value))
            else:
                out.extend(_keylike_entries(value, path + (key,)))
    return out


def _put(data: dict, path: tuple, value: Any) -> None:
    node = data
    for key in path[:-1]:
        child = node.get(key)
        if not isinstance(child, dict):
            child = node[key] = {}
        node = child
    node[path[-1]] = value


# ---------------------------------------------------------------------------
# Where things live (resolved at call time so tests can redirect them)
# ---------------------------------------------------------------------------

def _targets() -> dict[str, Path]:
    from . import jobs, routines

    return {
        "settings.json": config.settings_path(),
        "routines.json": Path(routines.STORE),
        "jobs.json": Path(jobs.STORE),
        "memory.json": Path(config.MEMORY_FILE),
    }


def _read_json_file(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _dump(data: Any) -> bytes:
    return json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True).encode("utf-8")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _overall(members: dict[str, str]) -> str:
    text = "\n".join(f"{name}:{members[name]}" for name in sorted(members))
    return _sha(text.encode("utf-8"))


def _count_memory(data: Any) -> int:
    if not isinstance(data, dict):
        return 0
    return sum(len(v) for v in data.values() if isinstance(v, dict))


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def _current_documents() -> dict[str, Any]:
    targets = _targets()
    return {
        "settings.json": strip_secrets(_read_json_file(targets["settings.json"], {})),
        "routines.json": _read_json_file(
            targets["routines.json"], {"routines": [], "today": {}, "seq": 0}
        ),
        "jobs.json": _read_json_file(targets["jobs.json"], {"jobs": [], "seq": 0}),
        "memory.json": _read_json_file(targets["memory.json"], {}),
    }


def export_backup(path: str | Path, *, overwrite: bool = False) -> dict[str, Any]:
    """Write the backup to ``path`` (atomically). Returns a short summary."""
    dest = Path(path).expanduser()
    if dest.exists() and not overwrite:
        raise BackupError(f"{dest} already exists; choose another file or pass --force.")
    # --force replaces an old backup, never an arbitrary file of the owner's.
    if dest.exists() and not zipfile.is_zipfile(dest):
        raise BackupError(f"{dest} exists and is not a backup file; refusing to overwrite it.")

    docs = _current_documents()
    raw = {name: _dump(docs[name]) for name in MEMBERS}
    hashes = {name: _sha(raw[name]) for name in MEMBERS}
    manifest = {
        "format": FORMAT,
        "version": VERSION,
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "members": hashes,
        "checksum": _overall(hashes),
    }

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as handle, zipfile.ZipFile(handle, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(MANIFEST, _dump(manifest))
            for name in MEMBERS:
                zf.writestr(name, raw[name])
        os.replace(tmp, dest)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise BackupError(f"could not write {dest}: {exc}") from exc

    summary = _summarise(docs)
    audit.record("backup.export", path=str(dest), **summary)
    return {"path": str(dest), **summary}


def _summarise(docs: dict[str, Any]) -> dict[str, int]:
    routines = docs.get("routines.json")
    jobs = docs.get("jobs.json")
    return {
        "routines": len(routines.get("routines", [])) if isinstance(routines, dict) else 0,
        "jobs": len(jobs.get("jobs", [])) if isinstance(jobs, dict) else 0,
        "memory_entries": _count_memory(docs.get("memory.json")),
    }


# ---------------------------------------------------------------------------
# Inspect (validation + dry run) — touches nothing
# ---------------------------------------------------------------------------

@dataclass
class Plan:
    """What an import would do. ``docs`` holds the validated new content."""

    path: str
    created: str
    docs: dict[str, Any] = field(repr=False)
    report: dict[str, Any] = field(default_factory=dict)

    def lines(self) -> list[str]:
        r = self.report
        out = [f"Backup {self.path} (created {self.created})"]
        s = r["settings"]
        out.append(
            "  settings: " + ("current file will be REPLACED" if s["current"] else "none now, will be created")
        )
        for name in s.get("ignored", []):
            out.append(f"  ignored: {name} differs, current kept")
        for key, label in (("routines", "routines"), ("jobs", "reminders/timers")):
            out.append(f"  {label}: {r[key]['before']} -> {r[key]['after']}"
                       + ("  (current data REPLACED)" if r[key]["before"] else ""))
        m = r["memory"]
        out.append(f"  memory entries: {m['before']} -> {m['after']}"
                   + ("  (current memory REPLACED)" if m["before"] else ""))
        out.append("  API keys and phone pairings are not touched.")
        return out


def _validate_name(name: str) -> None:
    if name == MANIFEST or name in MEMBERS:
        return
    raise BackupError(f"unexpected member in backup: {name!r}")


def _read_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    if info.file_size > MAX_MEMBER_BYTES:
        raise BackupError(f"member {info.filename!r} is too large")
    with zf.open(info) as handle:
        data = handle.read(MAX_MEMBER_BYTES + 1)
    if len(data) > MAX_MEMBER_BYTES:
        raise BackupError(f"member {info.filename!r} is too large")
    return data


def _check_shape(name: str, doc: Any) -> None:
    ok = isinstance(doc, dict)
    if ok and name == "routines.json":
        ok = isinstance(doc.get("routines", []), list)
    elif ok and name == "jobs.json":
        ok = isinstance(doc.get("jobs", []), list)
    elif ok and name == "memory.json":
        ok = all(isinstance(v, dict) for v in doc.values())
    if not ok:
        raise BackupError(f"{name} in the backup has the wrong structure")


def inspect_backup(path: str | Path) -> Plan:
    """Validate ``path`` completely and describe what importing it would do.

    Raises :class:`BackupError` for anything wrong, before any data is touched.
    """
    src = Path(path).expanduser()
    try:
        zf = zipfile.ZipFile(src)
    except (OSError, zipfile.BadZipFile, EOFError) as exc:
        raise BackupError(f"{src} is not a valid Kraveil backup ({exc})") from exc

    with zf:
        try:
            bad = zf.testzip()
            infos = zf.infolist()
            names = [i.filename for i in infos]
            if len(set(names)) != len(names):
                raise BackupError("backup has duplicate members")
            for name in names:
                _validate_name(name)
            if MANIFEST not in names:
                raise BackupError("backup has no manifest")
            if bad is not None:
                raise BackupError(f"backup is corrupt (member {bad!r})")
            blobs = {i.filename: _read_member(zf, i) for i in infos}
        except (zipfile.BadZipFile, EOFError, OSError, RuntimeError, NotImplementedError) as exc:
            raise BackupError(f"backup is truncated or corrupt ({exc})") from exc

    try:
        manifest = json.loads(blobs[MANIFEST].decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise BackupError("backup manifest is unreadable") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise BackupError("this is not a Kraveil backup")
    if manifest.get("version") != VERSION:
        raise BackupError(
            f"unsupported backup version {manifest.get('version')!r} (this build reads {VERSION})"
        )
    hashes = manifest.get("members")
    if not isinstance(hashes, dict) or set(hashes) != set(MEMBERS) or set(blobs) != set(MEMBERS) | {MANIFEST}:
        raise BackupError("backup members do not match its manifest")
    if manifest.get("checksum") != _overall(hashes):
        raise BackupError("backup checksum mismatch")
    for name in MEMBERS:
        if hashes[name] != _sha(blobs[name]):
            raise BackupError(f"backup checksum mismatch in {name}")

    docs: dict[str, Any] = {}
    for name in MEMBERS:
        try:
            doc = json.loads(blobs[name].decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise BackupError(f"{name} in the backup is not valid JSON") from exc
        _check_shape(name, doc)
        docs[name] = doc
    # A crafted file may carry keys even though export never writes them.
    docs["settings.json"] = strip_secrets(docs["settings.json"])

    targets = _targets()
    now = _current_documents()
    report = {
        "settings": {
            "current": targets["settings.json"].exists(),
            "ignored": ignored_guard_settings(
                docs["settings.json"], _read_json_file(targets["settings.json"], {})
            ),
        },
        "routines": {
            "before": len(now["routines.json"].get("routines", [])),
            "after": len(docs["routines.json"].get("routines", [])),
        },
        "jobs": {
            "before": len(now["jobs.json"].get("jobs", [])),
            "after": len(docs["jobs.json"].get("jobs", [])),
        },
        "memory": {
            "before": _count_memory(now["memory.json"]),
            "after": _count_memory(docs["memory.json"]),
        },
    }
    return Plan(str(src), str(manifest.get("created", "?")), docs, report)


# ---------------------------------------------------------------------------
# Apply
# ---------------------------------------------------------------------------

def _replace(src: Path, dst: Path) -> None:
    """Separate function so a test can fail the swap midway."""
    os.replace(src, dst)


def _write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


_MISSING = object()

# Settings that decide what the assistant may do or who may command it. A
# backup is data the owner may have received from anywhere, so it must not be
# able to widen these: an emptied `safety.protected_paths`, `confirmation_mode:
# auto`, a changed WhatsApp owner or a flipped `daemon.auto_confirm` would
# silently remove a guard while the import card only shows counts. The same
# reason shell writes to settings.json are refused (#41). Import keeps THIS
# machine's value for every one of these and reports the difference.
# MCP/plugin pins and sandbox flags live in mcp.json / plugins.json, which a
# backup never contains; "mcp" and "plugins" here cover a hand-edited copy.
# Also guarded: anything that decides where model traffic (with the owner's API
# key and the conversation) goes - a crafted `llm.zen_base_url` would send both
# to another host - and who may approve a card (`voice.confirm_by_voice`).
GUARD_SETTINGS = (
    "safety", "daemon", "mcp", "plugins", "web", "phone", "integrations", "whatsapp",
    "models", "voice.confirm_by_voice",
    "llm.zen_base_url", "llm.novarouter_base_url", "llm.endpoints", "llm.provider_order",
    "llm.provider",
)


def _get(data: Any, path: str) -> Any:
    node = data
    for key in path.split("."):
        if not isinstance(node, dict) or key not in node:
            return _MISSING
        node = node[key]
    return node


def _set_or_drop(data: dict, path: str, value: Any) -> None:
    keys = path.split(".")
    if value is _MISSING:
        node: Any = data
        for key in keys[:-1]:
            node = node.get(key) if isinstance(node, dict) else None
        if isinstance(node, dict):
            node.pop(keys[-1], None)
        return
    _put(data, tuple(keys), value)


def _leaf_diff(new: Any, cur: Any, prefix: str) -> list[str]:
    if isinstance(new, dict) and isinstance(cur, dict):
        out: list[str] = []
        for key in sorted(set(new) | set(cur), key=str):
            out.extend(_leaf_diff(new.get(key, _MISSING), cur.get(key, _MISSING), f"{prefix}.{key}"))
        return out
    return [] if new == cur else [prefix]


def ignored_guard_settings(imported: Any, current_raw: Any) -> list[str]:
    """Guard settings where the backup differs from this machine (kept as is)."""
    imported = imported if isinstance(imported, dict) else {}
    # Compared without secrets: those are never in a backup, so a key on this
    # machine is not a "difference" the owner needs to be told about.
    current = strip_secrets(current_raw) if isinstance(current_raw, dict) else {}
    out: list[str] = []
    for path in GUARD_SETTINGS:
        new, cur = _get(imported, path), _get(current, path)
        if new is _MISSING and cur is _MISSING:
            continue
        out.extend(_leaf_diff(new, cur, path))
    return out


def _final_settings(imported: dict, current_raw: Any) -> dict:
    """Imported settings with this machine's key-like and guard values kept."""
    merged = strip_secrets(imported)
    if isinstance(current_raw, dict):
        for path, value in _keylike_entries(current_raw):
            _put(merged, path, value)
    current = current_raw if isinstance(current_raw, dict) else {}
    for path in GUARD_SETTINGS:
        _set_or_drop(merged, path, _get(current, path))
    return merged


def apply_backup(path: str | Path, confirmer: safety.Confirmer | None = None) -> dict[str, Any]:
    """Validate, ask, back up the current data, then replace it atomically.

    ``confirmer`` is installed for the ask; ``None`` uses the calling thread's
    confirmer, which is the deny-everything default when there is none.
    """
    plan = inspect_backup(path)
    targets = _targets()

    verdict = Verdict(
        danger=Danger.DESTRUCTIVE,
        reasons=[
            "replaces settings, routines/reminders and memory with the backup's copy",
            *[line.strip() for line in plan.lines()[1:-1]],
        ],
        owner_only=True,
    )
    desc = f"restore backup {plan.path} (replaces current settings, routines and memory)"
    try:
        if confirmer is not None:
            with safety.confirmer_scope(confirmer):
                safety.enforce(verdict, desc, skill="backup_import", targets=[f"backup:{plan.path}"])
        else:
            safety.enforce(verdict, desc, skill="backup_import", targets=[f"backup:{plan.path}"])
    except (safety.SafetyError, safety.ConfirmationRequired) as exc:
        audit.record("backup.import_denied", path=plan.path)
        raise BackupDenied(f"import not approved: {exc}") from exc

    from . import jobs, routines

    # The owner may have taken minutes to answer: read the originals only now,
    # under the same locks the scheduler takes, or a tick written in between
    # would be overwritten (and "restored" stale on rollback).
    with routines.locked(), jobs.locked():
        return _apply_locked(plan, targets)


def _apply_locked(plan: Plan, targets: dict[str, Path]) -> dict[str, Any]:
    """The destructive half of :func:`apply_backup`; the caller holds the locks."""
    # Everything below reads originals as raw bytes so rollback is byte-exact.
    originals: dict[str, bytes | None] = {}
    for name, target in targets.items():
        try:
            originals[name] = target.read_bytes()
        except FileNotFoundError:
            originals[name] = None
        except OSError as exc:
            raise BackupError(f"cannot read current {name}: {exc}") from exc

    current_settings = _read_json_file(targets["settings.json"], {})
    final_settings = _final_settings(plan.docs["settings.json"], current_settings)
    new_raw: dict[str, bytes] = {
        name: _dump(plan.docs[name]) for name in MEMBERS if name != "settings.json"
    }

    stamp = time.strftime("%Y%m%d-%H%M%S")
    safe_dir = Path(config.STATE_DIR) / "backups" / f"pre-import-{stamp}"
    try:
        # Two imports in one second must not collide (and must never overwrite
        # an earlier safety copy): take the first free suffix.
        for n in range(1, 100):
            if not safe_dir.exists():
                break
            safe_dir = safe_dir.with_name(f"pre-import-{stamp}-{n}")
        safe_dir.parent.mkdir(parents=True, exist_ok=True)
        safe_dir.mkdir(parents=False, exist_ok=False, mode=0o700)
        for name, data in originals.items():
            if data is None:
                continue
            if name == "settings.json":
                # The safety copy obeys the same rule as an export: no keys.
                data = _dump(strip_secrets(current_settings))
            _write_private(safe_dir / name, data)
    except OSError as exc:
        raise BackupError(f"cannot save the current data first, nothing changed: {exc}") from exc

    staged: dict[str, Path] = {}
    swapped: list[str] = []

    try:
        # settings.json goes through config.save_settings (its lock, atomic
        # write, cache refresh), exactly like every other settings writer, and
        # last: it cannot be staged, so nothing may fail after it.
        files = [n for n in targets if n != "settings.json"]
        for name in files:
            tmp = targets[name].with_name(targets[name].name + ".import.tmp")
            _write_private(tmp, new_raw[name])
            staged[name] = tmp
        for name in files:
            _replace(staged[name], targets[name])
            swapped.append(name)
            staged.pop(name)
        # Listed before the call: if it replaced the file and then raised,
        # rollback must still put the old bytes back (restoring an untouched
        # file is harmless).
        swapped.append("settings.json")
        config.save_settings(final_settings)
    except Exception as exc:
        failures = []
        for name in swapped:
            target = targets[name]
            try:
                if originals[name] is None:
                    target.unlink(missing_ok=True)
                else:
                    back = target.with_name(target.name + ".rollback.tmp")
                    _write_private(back, originals[name])
                    os.replace(back, target)
            except OSError as rexc:
                failures.append(f"{name}: {rexc}")
        for tmp in staged.values():
            tmp.unlink(missing_ok=True)
        targets["settings.json"].with_suffix(".json.tmp").unlink(missing_ok=True)
        config.load_settings(reload=True)
        audit.record("backup.import_failed", path=plan.path, rolled_back=not failures)
        extra = f" ROLLBACK INCOMPLETE ({'; '.join(failures)}); originals are in {safe_dir}" if failures else ""
        raise BackupError(f"import failed, previous data restored: {exc}.{extra}") from exc

    config.load_settings(reload=True)
    summary = {**plan.report, "saved_to": str(safe_dir)}
    audit.record("backup.import", path=plan.path, saved_to=str(safe_dir),
                 routines=plan.report["routines"], jobs=plan.report["jobs"],
                 memory=plan.report["memory"])
    return summary
