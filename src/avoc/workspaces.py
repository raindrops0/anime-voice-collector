"""Registry of known workspaces and lightweight summaries for the workspace switcher panel."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def registry_path() -> Path:
    """Where known workspaces are remembered across restarts."""
    if override := os.environ.get("AVOC_WORKSPACES_FILE"):
        return Path(override)
    from platformdirs import user_data_dir

    return Path(user_data_dir("avoc")) / "workspaces.json"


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
    tmp = path.with_suffix(".part")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def remember_workspace(root: Path) -> None:
    """Record `root` as opened right now (ignoring pytest temporary directories unless a custom
    registry file is explicitly configured for tests)."""
    key = str(root.resolve())
    if not os.environ.get("AVOC_WORKSPACES_FILE") and "pytest-of-" in key.lower():
        return
    data = _load_registry()
    data[key] = {"last_opened": datetime.now(UTC).isoformat(timespec="seconds")}
    _save_registry(data)


def forget_workspace(path_str: str) -> None:
    """Remove a workspace path from the registry (e.g. a deleted folder)."""
    data = _load_registry()
    removed = False
    for candidate in (path_str, str(Path(path_str).resolve())):
        if candidate in data:
            del data[candidate]
            removed = True
    if removed:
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
        try:
            from avoc.labels import LabelStore

            store = LabelStore(root / "labels")
            counts: dict[str, int] = {}
            for label in store.labels.values():
                if label:
                    counts[label] = counts.get(label, 0) + 1
            for role in store.roles:
                if role.get("target"):
                    rname = str(role["name"])
                    targets.append({"name": rname, "confirmed": counts.get(rname, 0)})
            targets.sort(key=lambda t: (-t["confirmed"], t["name"]))
        except Exception:
            targets = []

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


def list_workspaces(active_root: Path) -> list[dict[str, Any]]:
    """Return every remembered workspace (including missing ones) with the active one first."""
    active_key = str(active_root.resolve())
    data = _load_registry()
    if active_key not in data:
        remember_workspace(active_root)
        data = _load_registry()

    entries = [
        summarize_workspace(
            Path(path_str),
            last_opened=info.get("last_opened") if isinstance(info, dict) else None,
            active=(path_str == active_key),
        )
        for path_str, info in data.items()
    ]
    # Keep active first, then existing sorted by newest last_opened, then missing.
    active_items = [e for e in entries if e["active"]]
    present_items = sorted(
        (e for e in entries if not e["active"] and not e["missing"]),
        key=lambda e: e["last_opened"] or "",
        reverse=True,
    )
    missing_items = sorted(
        (e for e in entries if not e["active"] and e["missing"]),
        key=lambda e: e["last_opened"] or "",
        reverse=True,
    )
    return [*active_items, *present_items, *missing_items]
