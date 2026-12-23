"""Bugs pyright pointed at: sampling results used as strings, optional imports, Prefab card classes."""

import asyncio
import json
import sys

import pytest
from fastmcp import Client

from freecad_mcp import server
from freecad_mcp.utils import vtk_renderer


def _call(tool: str, args: dict, reply: str) -> dict:
    async def run():
        async with Client(server.mcp, sampling_handler=lambda messages, params, ctx: reply) as client:
            return await client.call_tool(tool, args)

    return json.loads(asyncio.run(run()).content[0].text)


def test_cad_sampling_returns_the_model_reply():
    r = _call("cad_sampling", {"goal": "Which material?"}, "Use 6061 aluminium")
    assert r == {"success": True, "response": "Use 6061 aluminium", "sampling_used": True}


def test_design_loop_converges():
    r = _call("freecad_design_loop", {"goal": "a bracket"}, "DESIGN_COMPLETE: 5 mm plate")
    assert r["success"] is True, r
    assert (r["iterations"], r["final_design"]) == (1, "5 mm plate")


def test_surrogate_without_torch_reports_it(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", None)
    monkeypatch.delitem(sys.modules, "freecad_mcp.utils.nn_surrogate", raising=False)
    from freecad_mcp.utils import nn_surrogate

    assert "PyTorch not installed" in nn_surrogate.train_surrogate([])["error"]
    assert "PyTorch not installed" in nn_surrogate.predict("none", 1.0)["error"]


def test_marketplace_card_keeps_its_css(monkeypatch):
    async def found(*_args):
        return {"success": True, "total": 1, "results": [{"title": "Gear", "model_url": "https://example.test"}]}

    monkeypatch.setattr(server, "_marketplace_search", found)
    app = asyncio.run(server.show_marketplace_card(source="printables", query="gear", category=""))
    assert "overflow-hidden" in json.dumps(app.to_json())


def test_slice_renderer_needs_pillow(monkeypatch):
    monkeypatch.setitem(sys.modules, "PIL", None)
    with pytest.raises(ImportError, match="Pillow required"):
        vtk_renderer.render_slice_png({}, 0, "x.png")
