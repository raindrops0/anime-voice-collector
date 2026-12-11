"""Registry of known workspaces and lightweight summaries for the workspace switcher panel."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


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


def remember_workspace(root: Path) -> None:
    """Record `root` as opened right now (ignoring ephemeral temp/test directories unless a custom
    registry file is explicitly configured for tests)."""
    if _is_ephemeral_temp(root):
        return
    key = str(root.resolve())
    data = _load_registry()
    data[key] = {"last_opened": datetime.now(UTC).isoformat(timespec="seconds")}
    _save_registry(data)


def forget_workspace(path_str: str) -> None:
    """Remove a workspace path from the registry (or hide an auto-discovered sibling folder)."""
    target = Path(path_str)
    target_norm = _norm_key(target)
    data = _load_registry()
    removed = False
    for existing in list(data):
        if existing == path_str or _norm_key(Path(existing)) == target_norm:
            del data[existing]
            removed = True
    if _is_workspace_dir(target):
        data[str(target.resolve())] = {"hidden": True}
        _save_registry(data)
    elif removed:
        _save_registry(data)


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
    """Read target role names and confirmed counts using a read-only SQLite connection so we never
    trigger migrations or block on another process's write lock."""
    from avoc.labels import current, flag_of, undone_by

    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=1.0)
        state_row = conn.execute("SELECT roles FROM state WHERE singleton = 1").fetchone()
        if not state_row:
            return []
        roles = json.loads(state_row[0])
        if not isinstance(roles, list):
            return []
        batch_rows = conn.execute("SELECT body FROM batches ORDER BY number").fetchall()
    except (sqlite3.Error, ValueError, OSError):
        return []
    finally:
        if conn is not None:
            conn.close()

    batches = [json.loads(r[0]) for r in batch_rows]
    undone: set[int] = set()
    for batch in batches:
        undone.update(undone_by(batch))

    labels: dict[str, str | None] = {}
    for batch in batches:
        if batch.get("batch") in undone or undone_by(batch):
            continue
        for change in batch.get("changes", ()):
            if "fork" in change or "reject" in change or flag_of(change) is not None:
                continue
            if "clip" in change and "to" in change:
                labels[change["clip"]] = current(change["to"])

    counts: dict[str, int] = {}
    for label in labels.values():
        if label:
            counts[label] = counts.get(label, 0) + 1
    targets: list[dict[str, Any]] = []
    for role in roles:
        if isinstance(role, dict) and role.get("target"):
            rname = str(role["name"])
            targets.append({"name": rname, "confirmed": counts.get(rname, 0)})
    targets.sort(key=lambda t: (-t["confirmed"], t["name"]))
    return targets


def list_workspaces(active_root: Path) -> list[dict[str, Any]]:
    """Return every remembered and sibling workspace with the active one first."""
    active_resolved = active_root.resolve() if active_root.exists() else active_root
    active_norm = _norm_key(active_resolved)
    data = _load_registry()

    # Prune any previously leaked ephemeral temp/test entries from the global registry.
    pruned = False
    for path_str in list(data):
        if _norm_key(Path(path_str)) != active_norm and _is_ephemeral_temp(Path(path_str)):
            del data[path_str]
            pruned = True
    if pruned:
        _save_registry(data)

    if not any(_norm_key(Path(k)) == active_norm for k in data) and not _is_ephemeral_temp(
        active_resolved
    ):
        remember_workspace(active_resolved)
        data = _load_registry()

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
