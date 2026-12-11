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
