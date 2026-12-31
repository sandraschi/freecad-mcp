"""MCP over HTTP: the server must answer on /mcp beside its REST routes (BUG-124)."""

import pytest
from fastapi.testclient import TestClient

from freecad_mcp import server

INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}


@pytest.fixture
def client(monkeypatch):
    # No FreeCAD probe and no GUI launch when the app starts.
    monkeypatch.setenv("FREECAD_SKIP_AUTO_LAUNCH", "1")
    monkeypatch.setattr(server, "_init_freecad", lambda: None)
    with TestClient(server.app, base_url="http://127.0.0.1:10944") as c:
        yield c


def test_mcp_endpoint_answers_initialize(client):
    r = client.post("/mcp", json=INITIALIZE, headers={"accept": "application/json, text/event-stream"})
    assert r.status_code == 200, r.text
    assert "FreeCAD MCP" in r.text


def test_rest_routes_still_answer(client):
    assert client.get("/api/v1/status").status_code == 200


def test_status_reports_the_bridge_mode(client, monkeypatch):
    # The dashboard's FreeCAD Engine card reads it; without it the card always said Offline.
    monkeypatch.setitem(server._state, "bridge_mode", "subprocess")
    assert client.get("/api/v1/status").json()["bridge_mode"] == "subprocess"
