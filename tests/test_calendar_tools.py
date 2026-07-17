from __future__ import annotations

import pytest

import quantgist_mcp.server as server_mod


class FakeAPI:
    def __init__(self, result: dict) -> None:
        self.result = result

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def get_economic_calendar(self, **kwargs):
        self.kwargs = kwargs
        return self.result


@pytest.mark.asyncio
async def test_calendar_tool_preserves_envelope_metadata(monkeypatch) -> None:
    fake = FakeAPI(
        {
            "date": "2026-07-15",
            "events": [{"id": "ppi", "title": "PPI m/m", "release_time": "2026-07-15T12:30:00Z"}],
            "count": 1,
            "returned_count": 1,
            "total_count": 1,
            "truncated": False,
            "coverage": {"status": "complete"},
            "warnings": [],
            "schema_version": "calendar.v1",
        }
    )
    monkeypatch.setattr(server_mod, "QuantGistAPI", lambda: fake)

    _text, structured = await server_mod._tool_get_economic_calendar(
        {"date": "2026-07-15", "impact": "all"}
    )

    assert fake.kwargs["date"] == "2026-07-15"
    assert fake.kwargs["impact"] == "all"
    assert structured["events"][0]["id"] == "ppi"
    assert structured["coverage"] == {"status": "complete"}
    assert structured["truncated"] is False


@pytest.mark.asyncio
async def test_calendar_tool_surfaces_truncation_warning(monkeypatch) -> None:
    fake = FakeAPI(
        {
            "date": "2026-07-15",
            "events": [{"id": "a", "title": "A", "release_time": "2026-07-15T12:30:00Z"}],
            "count": 1,
            "returned_count": 1,
            "total_count": 3,
            "truncated": True,
            "coverage": {"status": "partial"},
            "warnings": ["Calendar result truncated by MCP safety cap."],
            "schema_version": "calendar.v1",
        }
    )
    monkeypatch.setattr(server_mod, "QuantGistAPI", lambda: fake)

    text, structured = await server_mod._tool_get_economic_calendar({"date": "2026-07-15"})

    assert structured["truncated"] is True
    assert "truncated" in text.lower()
    assert "Calendar result truncated" in structured["warnings"][0]
