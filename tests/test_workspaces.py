"""Tests for known-workspace registry and in-place workspace switching."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from avoc.app.server import AppState, create_app
from avoc.workspaces import list_workspaces, remember_workspace


def test_workspace_registry_and_inplace_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AVOC_WORKSPACES_FILE", str(tmp_path / "workspaces.json"))
    ws1 = tmp_path / "ws-alpha"
    ws2 = tmp_path / "ws-beta"
    missing_ws = tmp_path / "ws-deleted"
    ws1.mkdir()
    ws2.mkdir()
    missing_ws.mkdir()

    remember_workspace(missing_ws)
    missing_ws.rmdir()
    remember_workspace(ws2)

    state = AppState(ws1, ("redimnet2-b6",), grouping="redimnet2-b6")
    client = TestClient(create_app(state))

    listed = client.get("/api/workspaces").json()
    by_name = {item["name"]: item for item in listed}
    assert listed[0]["name"] == "ws-alpha" and listed[0]["active"] is True
    assert by_name["ws-beta"]["missing"] is False and by_name["ws-beta"]["active"] is False
    assert by_name["ws-deleted"]["missing"] is True

    # Switch in-place to ws-beta.
    switched = client.post("/api/workspaces/switch", json={"path": str(ws2)})
    assert switched.status_code == 200
    assert Path(switched.json()["workspace"]).resolve() == ws2.resolve()

    listed2 = client.get("/api/workspaces").json()
    assert listed2[0]["name"] == "ws-beta" and listed2[0]["active"] is True

    # Switching to a missing folder returns 400.
    bad = client.post("/api/workspaces/switch", json={"path": str(missing_ws)})
    assert bad.status_code == 400

    # Forgetting a missing folder removes it from the list.
    after_forget = client.post("/api/workspaces/forget", json={"path": str(missing_ws)}).json()
    assert all(item["name"] != "ws-deleted" for item in after_forget)
    assert len(list_workspaces(ws2)) == 2


def test_sibling_workspace_discovery_and_hide(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AVOC_WORKSPACES_FILE", str(tmp_path / "workspaces.json"))
    active = tmp_path / "ws-current"
    sibling_ep = tmp_path / "ws-sibling-ep"
    sibling_db = tmp_path / "ws-sibling-db"
    non_ws = tmp_path / "docs"
    hidden_dir = tmp_path / ".venv"

    active.mkdir()
    (sibling_ep / "episodes" / "ep01").mkdir(parents=True)
    (sibling_ep / "episodes" / "ep01" / "episode.json").write_text("{}", encoding="utf-8")
    (sibling_db / "labels").mkdir(parents=True)
    (sibling_db / "labels" / "workspace.sqlite3").write_bytes(b"")
    non_ws.mkdir()
    (hidden_dir / "labels").mkdir(parents=True)
    (hidden_dir / "labels" / "workspace.sqlite3").write_bytes(b"")

    listed = list_workspaces(active)
    names = [item["name"] for item in listed]
    assert names == ["ws-current", "ws-sibling-db", "ws-sibling-ep"]
    assert listed[0]["active"] is True
    assert listed[1]["last_opened"] is None

    # Forgetting a discovered sibling hides it until explicitly opened again.
    from avoc.workspaces import forget_workspace

    forget_workspace(str(sibling_db))
    assert [item["name"] for item in list_workspaces(active)] == ["ws-current", "ws-sibling-ep"]

    remember_workspace(sibling_db)
    assert [item["name"] for item in list_workspaces(active)] == [
        "ws-current",
        "ws-sibling-db",
        "ws-sibling-ep",
    ]


def test_ephemeral_temp_workspaces_are_not_recorded_and_are_pruned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from avoc import workspaces as ws_mod

    reg = tmp_path / "global_workspaces.json"
    fake_temp = tmp_path / "fake-temp"
    fake_temp.mkdir()
    real_ws = tmp_path / "real-ws"
    real_ws.mkdir()
    monkeypatch.delenv("AVOC_WORKSPACES_FILE", raising=False)
    monkeypatch.setattr(ws_mod, "registry_path", lambda: reg)
    monkeypatch.setattr(ws_mod.tempfile, "gettempdir", lambda: str(fake_temp))

    leaked_e2e = fake_temp / "avoc-e2e-deadbeef"
    reg.write_text(
        json.dumps(
            {
                str(real_ws.resolve()): {"last_opened": "2026-12-11T19:00:00+00:00"},
                str(leaked_e2e): {"last_opened": "2026-12-11T19:05:00+00:00"},
            }
        ),
        encoding="utf-8",
    )

    # Recording an e2e temp folder does nothing.
    ws_mod.remember_workspace(leaked_e2e)
    # Listing workspaces prunes the leaked e2e entry from the registry.
    listed = ws_mod.list_workspaces(real_ws)
    assert all(not item["name"].startswith("avoc-e2e-") for item in listed)
    saved = json.loads(reg.read_text(encoding="utf-8"))
    assert str(leaked_e2e) not in saved


def test_summary_tracks_labels_and_undo(tmp_path: Path) -> None:
    from avoc.labels import LabelStore
    from avoc.workspaces import summarize_workspace

    store = LabelStore(tmp_path / "labels")
    store.apply([{"clip": "a", "label": "A"}, {"clip": "b", "label": "A"}])
    store.apply([{"clip": "b", "label": "B"}])
    assert summarize_workspace(tmp_path)["targets"] == [
        {"name": "A", "confirmed": 1},
        {"name": "B", "confirmed": 1},
    ]
    undo = store.undo()
    assert undo is not None
    assert summarize_workspace(tmp_path)["targets"][0] == {"name": "A", "confirmed": 2}
    store.revert([undo["batch"]])
    assert summarize_workspace(tmp_path)["targets"][0] == {"name": "A", "confirmed": 1}


def test_bad_history_does_not_break_summary(tmp_path: Path) -> None:
    import sqlite3
    from contextlib import closing

    from avoc.labels import LabelStore
    from avoc.workspaces import summarize_workspace

    folder = tmp_path / "labels"
    LabelStore(folder).apply([{"clip": "a", "label": "A"}])
    with closing(sqlite3.connect(folder / "workspace.sqlite3")) as db, db:
        db.execute("UPDATE batches SET body = 'broken'")
    assert summarize_workspace(tmp_path)["targets"] == []


def test_concurrent_opens_keep_all_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("AVOC_WORKSPACES_FILE", str(tmp_path / "workspaces.json"))
    roots = [tmp_path / str(i) for i in range(12)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(remember_workspace, roots))
    assert {entry["path"] for entry in list_workspaces(roots[0])} == set(map(str, roots))
