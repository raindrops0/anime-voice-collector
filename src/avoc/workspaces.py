"""Registry of known workspaces and lightweight summaries for the workspace switcher panel."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import uuid
from collections import Counter
from collections.abc import Generator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from filelock import FileLock


def registry_path() -> Path:
    """Where known workspaces are remembered across restarts."""
    if override := os.environ.get("AVOC_WORKSPACES_FILE"):
        return Path(override)
    from platformdirs import user_data_dir

    return Path(user_data_dir("avoc")) / "workspaces.json"


def _norm_key(path: Path) -> str:
    resolved = path.resolve() if path.exists() else path
    return os.path.normcase(str(resolved))


def _is_ephemeral_temp(root: Path) -> bool:
    """True for throwaway test or OS-temp workspaces that should not pollute the global registry."""
    if os.environ.get("AVOC_WORKSPACES_FILE"):
        return False
    resolved = root.resolve() if root.exists() else root
    lower = str(resolved).lower()
    if "pytest-of-" in lower or resolved.name.lower().startswith("avoc-e2e-"):
        return True
    try:
        temp_root = Path(tempfile.gettempdir()).resolve()
        resolved.relative_to(temp_root)
        return True
    except (OSError, ValueError):
        return False


def _is_workspace_dir(root: Path) -> bool:
    """True when `root` looks like an avoc workspace (has labels DB or at least one episode)."""
    if not root.is_dir():
        return False
    if (root / "labels" / "workspace.sqlite3").is_file():
        return True
    ep_root = root / "episodes"
    if not ep_root.is_dir():
        return False
    try:
        for child in ep_root.iterdir():
            if child.is_dir() and (child / "episode.json").is_file():
                return True
    except OSError:
        return False
    return False


def _discover_sibling_workspaces(active_root: Path) -> list[Path]:
    """Find other avoc workspaces next to `active_root` in the same parent folder."""
    resolved = active_root.resolve() if active_root.exists() else active_root
    parent = resolved.parent
    if parent == resolved or not parent.is_dir():
        return []
    try:
        temp_root = Path(tempfile.gettempdir()).resolve()
        if parent == temp_root:
            return []
    except OSError:
        pass

    found: list[Path] = []
    try:
        for child in parent.iterdir():
            if child.name.startswith(".") or not child.is_dir():
                continue
            if _norm_key(child) == _norm_key(resolved):
                continue
            if _is_workspace_dir(child):
                found.append(child.resolve())
    except OSError:
        return []
    return found


def _load_registry() -> dict[str, dict[str, Any]]:
    path = registry_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_registry(data: dict[str, dict[str, Any]]) -> None:
    path = registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.part")
    try:
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def _edit_registry() -> Generator[dict[str, dict[str, Any]]]:
    """Keep concurrent app instances from saving over each other's changes."""
    path = registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(path) + ".lock", timeout=10):
        original = _load_registry()
        entries = original.copy()
        yield entries
        if entries != original:
            _save_registry(entries)


def _record_opened(data: dict[str, dict[str, Any]], root: Path) -> None:
    data[str(root.resolve())] = {"last_opened": datetime.now(UTC).isoformat(timespec="seconds")}


def remember_workspace(root: Path) -> None:
    """Record when a workspace was opened, ignoring temporary test folders."""
    if not _is_ephemeral_temp(root):
        with _edit_registry() as data:
            _record_opened(data, root)


def forget_workspace(path_str: str) -> None:
    """Remove a workspace from the registry and hide it from sibling discovery."""
    target = Path(path_str)
    target_norm = _norm_key(target)
    with _edit_registry() as data:
        for existing in list(data):
            if existing == path_str or _norm_key(Path(existing)) == target_norm:
                del data[existing]
        if _is_workspace_dir(target):
            data[str(target.resolve())] = {"hidden": True}


def summarize_workspace(
    root: Path, *, last_opened: str | None = None, active: bool = False
) -> dict[str, Any]:
    """Fast read-only summary of a workspace folder without loading voiceprint caches."""
    resolved = root.resolve() if root.exists() else root
    name = resolved.name or str(resolved)
    if not root.is_dir():
        return {
            "path": str(root),
            "name": name,
            "missing": True,
            "active": active,
            "last_opened": last_opened,
            "episodes": 0,
            "clips": 0,
            "targets": [],
        }

    episodes = 0
    clips = 0
    ep_root = root / "episodes"
    if ep_root.is_dir():
        for child in ep_root.iterdir():
            if not child.is_dir() or not (child / "episode.json").is_file():
                continue
            episodes += 1
            seg_file = child / "segments.json"
            if seg_file.is_file():
                try:
                    rows = json.loads(seg_file.read_text(encoding="utf-8"))
                    if isinstance(rows, list):
                        clips += len(rows)
                except (OSError, ValueError):
                    pass

    targets: list[dict[str, Any]] = []
    db_path = root / "labels" / "workspace.sqlite3"
    if db_path.is_file():
        targets = _read_targets_readonly(db_path)

    return {
        "path": str(resolved),
        "name": name,
        "missing": False,
        "active": active,
        "last_opened": last_opened,
        "episodes": episodes,
        "clips": clips,
        "targets": targets,
    }


def _read_targets_readonly(db_path: Path) -> list[dict[str, Any]]:
    """Read roles and label history from the same snapshot without migrating the database."""
    from avoc.labels import current, flag_of

    try:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1.0)) as conn:
            conn.execute("BEGIN")
            row = conn.execute("SELECT roles FROM state WHERE singleton = 1").fetchone()
            if not row or not isinstance(roles := json.loads(row[0]), list):
                return []
            labels: dict[str, str] = {}
            # Undo and revert also record the resulting label. Apply them in file order.
            for (body,) in conn.execute("SELECT body FROM batches ORDER BY number"):
                for change in json.loads(body)["changes"]:
                    if "fork" in change or "edit" in change or "reject" in change:
                        continue
                    if flag_of(change) is not None:
                        continue
                    clip = change["clip"]
                    after = current(change["after"])
                    if after is None:
                        labels.pop(clip, None)
                    else:
                        labels[clip] = after
    except (sqlite3.Error, ValueError, OSError, KeyError, TypeError, AttributeError):
        return []

    counts = Counter(labels.values())
    targets: list[dict[str, Any]] = []
    for role in roles:
        if isinstance(role, dict) and role.get("target") and isinstance(role.get("name"), str):
            rname = str(role["name"])
            targets.append({"name": rname, "confirmed": counts.get(rname, 0)})
    targets.sort(key=lambda t: (-t["confirmed"], t["name"]))
    return targets


def list_workspaces(active_root: Path) -> list[dict[str, Any]]:
    """Return every remembered and sibling workspace with the active one first."""
    active_resolved = active_root.resolve() if active_root.exists() else active_root
    active_norm = _norm_key(active_resolved)
    with _edit_registry() as data:
        for path_str in list(data):
            if _norm_key(Path(path_str)) != active_norm and _is_ephemeral_temp(Path(path_str)):
                del data[path_str]
        if not any(_norm_key(Path(k)) == active_norm for k in data) and not _is_ephemeral_temp(
            active_resolved
        ):
            _record_opened(data, active_resolved)

    hidden_norms: set[str] = set()
    seen_norms: set[str] = set()
    entries: list[dict[str, Any]] = []

    for path_str, info in data.items():
        path = Path(path_str)
        norm = _norm_key(path)
        is_active = norm == active_norm
        if isinstance(info, dict) and info.get("hidden") and not is_active:
            hidden_norms.add(norm)
            continue
        seen_norms.add(norm)
        entries.append(
            summarize_workspace(
                path,
                last_opened=info.get("last_opened") if isinstance(info, dict) else None,
                active=is_active,
            )
        )

    if active_norm not in seen_norms:
        seen_norms.add(active_norm)
        entries.append(summarize_workspace(active_resolved, last_opened=None, active=True))

    for sibling in _discover_sibling_workspaces(active_resolved):
        norm = _norm_key(sibling)
        if norm in seen_norms or norm in hidden_norms:
            continue
        seen_norms.add(norm)
        entries.append(summarize_workspace(sibling, last_opened=None, active=False))

    # Keep active first, then opened workspaces by newest last_opened, then discovered siblings
    # alphabetically, then missing workspaces.
    active_items = [e for e in entries if e["active"]]
    opened_items = sorted(
        (e for e in entries if not e["active"] and not e["missing"] and e["last_opened"]),
        key=lambda e: e["last_opened"] or "",
        reverse=True,
    )
    discovered_items = sorted(
        (e for e in entries if not e["active"] and not e["missing"] and not e["last_opened"]),
        key=lambda e: e["name"].lower(),
    )
    missing_items = sorted(
        (e for e in entries if not e["active"] and e["missing"]),
        key=lambda e: e["last_opened"] or "",
        reverse=True,
    )
    return [*active_items, *opened_items, *discovered_items, *missing_items]
