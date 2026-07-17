from __future__ import annotations

import pytest

from quantgist_mcp.api import QuantGistAPI


class RecordingAPI(QuantGistAPI):
    def __init__(self, responses: list[dict]) -> None:
        super().__init__(api_key="qg_test_dummy")
        self.responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    async def _get(self, path: str, params: dict | None = None):  # type: ignore[override]
        self.calls.append((path, dict(params or {})))
        return self.responses.pop(0)


@pytest.mark.asyncio
async def test_get_economic_calendar_uses_calendar_endpoint_with_envelope() -> None:
    api = RecordingAPI(
        [
            {
                "items": [{"id": "ppi", "event_type": "economic_release"}],
                "page": 1,
                "per_page": 100,
                "returned_count": 1,
                "total_count": 1,
                "has_more": False,
                "coverage": {"status": "complete"},
                "warnings": [],
                "schema_version": "calendar.v1",
            }
        ]
    )

    result = await api.get_economic_calendar(date="2026-07-15", impact="all")

    assert api.calls == [
        (
            "/calendar",
            {
                "date_from": "2026-07-15T00:00:00+00:00",
                "date_to": "2026-07-16T00:00:00+00:00",
                "impact": None,
                "page": 1,
                "per_page": 100,
                "envelope": "true",
            },
        )
    ]
    assert result["events"][0]["id"] == "ppi"
    assert result["truncated"] is False
    assert result["coverage"] == {"status": "complete"}


@pytest.mark.asyncio
async def test_get_economic_calendar_pages_until_complete() -> None:
    api = RecordingAPI(
        [
            {
                "items": [{"id": "a"}],
                "page": 1,
                "per_page": 1,
                "returned_count": 1,
                "total_count": 2,
                "has_more": True,
                "warnings": [],
            },
            {
                "items": [{"id": "b"}],
                "page": 2,
                "per_page": 1,
                "returned_count": 1,
                "total_count": 2,
                "has_more": False,
                "warnings": [],
            },
        ]
    )

    result = await api.get_economic_calendar(date="2026-07-15", per_page=1)

    assert [event["id"] for event in result["events"]] == ["a", "b"]
    assert [call[1]["page"] for call in api.calls] == [1, 2]
    assert result["truncated"] is False


@pytest.mark.asyncio
async def test_get_economic_calendar_safety_cap_marks_truncated() -> None:
    api = RecordingAPI(
        [
            {
                "items": [{"id": "a"}],
                "page": 1,
                "per_page": 1,
                "returned_count": 1,
                "total_count": 3,
                "has_more": True,
                "warnings": [],
            }
        ]
    )

    result = await api.get_economic_calendar(date="2026-07-15", per_page=1, max_pages=1)

    assert result["truncated"] is True
    assert result["returned_count"] == 1
    assert result["total_count"] == 3
    assert any("safety cap" in warning for warning in result["warnings"])


@pytest.mark.asyncio
async def test_get_economic_calendar_rejects_legacy_non_envelope_response() -> None:
    api = RecordingAPI([{"data": [{"id": "legacy"}], "total": 1}])

    result = await api.get_economic_calendar(date="2026-07-15")

    assert result["events"] == []
    assert result["truncated"] is True
    assert result["coverage"]["status"] == "unknown"
    assert any("calendar envelope" in warning for warning in result["warnings"])
