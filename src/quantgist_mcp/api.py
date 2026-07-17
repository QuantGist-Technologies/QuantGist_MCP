"""Thin async httpx wrapper around the QuantGist REST API."""
from __future__ import annotations

import contextvars
import os
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

BASE_URL = os.environ.get("QUANTGIST_API_URL", "https://api.quantgist.com/v1")
_DEFAULT_TIMEOUT = 20.0

# Per-request API key, set by the HTTP transport from an incoming X-API-Key
# header. The stdio transport never sets this, so it falls back to the env var.
_request_api_key: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "quantgist_request_api_key", default=None
)


def set_request_api_key(key: str | None) -> contextvars.Token:
    """Bind an API key for the current request context. Returns a reset token."""
    return _request_api_key.set(key)


def reset_request_api_key(token: contextvars.Token) -> None:
    _request_api_key.reset(token)


class QuantGistAPIError(Exception):
    """Raised when the QuantGist API returns a non-2xx response."""

    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"QuantGist API error {status_code}: {detail}")


class QuantGistAPI:
    """Async client for the QuantGist macro event API.

    Usage::

        async with QuantGistAPI() as api:
            events = await api.get_upcoming_events(hours=4, impact="high")
    """

    def __init__(self, api_key: str | None = None) -> None:
        key = api_key or _request_api_key.get() or os.environ.get("QUANTGIST_API_KEY", "")
        if not key:
            raise ValueError(
                "No QuantGist API key is configured. Get a free key at "
                "https://quantgist.com/signup (no card required), then supply it: "
                "as the X-API-Key header, an Authorization: Bearer token, or an "
                "?apiKey= query parameter on the connector URL — or the "
                "QUANTGIST_API_KEY env var for the local stdio server. If the "
                "quantgist-setup skill is installed, it can create the account "
                "and key for you."
            )
        self._headers = {"X-API-Key": key, "Accept": "application/json"}
        self._client: httpx.AsyncClient | None = None

    # ------------------------------------------------------------------ #
    # Context-manager helpers                                              #
    # ------------------------------------------------------------------ #

    async def __aenter__(self) -> "QuantGistAPI":
        self._client = httpx.AsyncClient(
            base_url=BASE_URL,
            headers=self._headers,
            timeout=_DEFAULT_TIMEOUT,
        )
        return self

    async def __aexit__(self, *_: Any) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError(
                "QuantGistAPI must be used as an async context manager."
            )
        return self._client

    # ------------------------------------------------------------------ #
    # Internal helpers                                                     #
    # ------------------------------------------------------------------ #

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        client = self._ensure_client()
        # Remove None values so they don't appear as the string "None"
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        resp = await client.get(path, params=clean_params)
        return self._parse_response(resp)

    async def _post(self, path: str, json: dict[str, Any] | None = None) -> Any:
        client = self._ensure_client()
        resp = await client.post(path, json=json or {})
        return self._parse_response(resp)

    async def _delete(self, path: str) -> Any:
        client = self._ensure_client()
        resp = await client.delete(path)
        return self._parse_response(resp)

    @staticmethod
    def _parse_response(resp: httpx.Response) -> Any:
        if resp.status_code >= 400:
            try:
                body = resp.json()
                detail = body.get("detail") or body.get("error") or resp.text
            except Exception:
                detail = resp.text
            raise QuantGistAPIError(resp.status_code, detail)
        if resp.status_code == 204 or not resp.content:
            return {}
        return resp.json()

    # ------------------------------------------------------------------ #
    # Public API methods                                                   #
    # ------------------------------------------------------------------ #

    async def get_upcoming_events(
        self,
        hours: int = 24,
        impact: str | None = None,
    ) -> list[dict]:
        """Return events scheduled in the next *hours* hours.

        The backend does not expose a separate /events/upcoming route; this
        maps the upcoming window to GET /events with canonical filters.
        """
        now = datetime.now(timezone.utc)
        params: dict[str, Any] = {
            "from_date": now.isoformat(),
            "to_date": (now + timedelta(hours=hours)).isoformat(),
            "per_page": 100,
        }
        if impact and impact != "all":
            params["impact"] = impact
        data = await self._get("/events", params)
        if isinstance(data, list):
            return data
        return data.get("data", data.get("events", []))

    async def get_events(
        self,
        from_time: str | None = None,
        to_time: str | None = None,
        impact: str | None = None,
        country: str | None = None,
        symbol: str | None = None,
    ) -> list[dict]:
        """Return events within a date/time range with optional filters.

        Args:
            from_time: ISO 8601 start (date or datetime).
            to_time: ISO 8601 end (date or datetime).
            impact: high | medium | low.
            country: 2-letter country code, e.g. "US".
            symbol: Forex/commodity symbol, e.g. "XAUUSD".

        Returns:
            List of event dicts.
        """
        params: dict[str, Any] = {
            "from_date": from_time,
            "to_date": to_time,
            "impact": impact if impact and impact != "all" else None,
            "country": country,
            "symbol": symbol,
        }
        data = await self._get("/events", params)
        if isinstance(data, list):
            return data
        return data.get("data", data.get("events", []))

    async def get_economic_calendar(
        self,
        date: str,
        impact: str | None = None,
        *,
        per_page: int = 100,
        max_pages: int = 10,
    ) -> dict[str, Any]:
        """Return the backend calendar envelope for one UTC date.

        Calendar tools must use ``/calendar`` rather than the broad
        ``/events`` feed so news headlines cannot be silently mixed into
        macro-calendar results.
        """
        start_date = datetime.strptime(date, "%Y-%m-%d").date()
        start = datetime(
            start_date.year,
            start_date.month,
            start_date.day,
            tzinfo=timezone.utc,
        )
        end = start + timedelta(days=1)

        events: list[dict] = []
        warnings: list[str] = []
        coverage: dict[str, Any] = {"status": "unknown"}
        total_count: int | None = None
        schema_version: str | None = None
        truncated = False
        page = 1

        while page <= max_pages:
            params: dict[str, Any] = {
                "date_from": start.isoformat(),
                "date_to": end.isoformat(),
                "impact": impact if impact and impact != "all" else None,
                "page": page,
                "per_page": per_page,
                "envelope": "true",
            }
            data = await self._get("/calendar", params)
            if not isinstance(data, dict) or "items" not in data:
                return {
                    "date": date,
                    "events": [],
                    "count": 0,
                    "returned_count": 0,
                    "total_count": data.get("total") if isinstance(data, dict) else None,
                    "truncated": True,
                    "coverage": {"status": "unknown"},
                    "warnings": [
                        "Backend did not return the required calendar envelope; "
                        "not falling back to /events because that can mix news into calendar output."
                    ],
                    "schema_version": None,
                }

            items = data.get("items") or []
            events.extend(items)
            total_count = data.get("total_count", total_count)
            coverage = data.get("coverage") or coverage
            schema_version = data.get("schema_version", schema_version)
            warnings.extend(str(w) for w in data.get("warnings") or [])

            if not data.get("has_more"):
                break
            page += 1
        else:
            truncated = True

        if truncated:
            warnings.append(
                f"Calendar result truncated by MCP safety cap after {max_pages} page(s)."
            )

        return {
            "date": date,
            "events": events,
            "count": len(events),
            "returned_count": len(events),
            "total_count": total_count,
            "truncated": truncated,
            "coverage": coverage,
            "warnings": warnings,
            "schema_version": schema_version,
        }

    async def get_event(self, event_id: str) -> dict:
        """Return full detail for a single event by its ID.

        Args:
            event_id: Unique event identifier.

        Returns:
            Event dict.
        """
        data = await self._get(f"/events/{event_id}")
        # API may wrap the event in {"data": {...}}
        if isinstance(data, dict) and "data" in data and isinstance(data["data"], dict):
            return data["data"]
        return data

    # ------------------------------------------------------------------ #
    # Earnings API                                                         #
    # ------------------------------------------------------------------ #

    async def get_earnings_upcoming(self, limit: int = 20) -> list[dict]:
        """Return the next N upcoming earnings reports.

        Args:
            limit: Number of reports to return (default 20).

        Returns:
            List of earnings event dicts.
        """
        data = await self._get("/earnings/upcoming", {"limit": limit})
        if isinstance(data, list):
            return data
        return data.get("data", [])

    async def get_earnings_for_ticker(self, ticker: str, limit: int = 20) -> list[dict]:
        """Return earnings history for a single ticker.

        Args:
            ticker: Ticker symbol (e.g. "AAPL").
            limit: Results per page (default 20).

        Returns:
            List of earnings event dicts.
        """
        data = await self._get(f"/earnings/{ticker.upper()}", {"limit": limit})
        if isinstance(data, list):
            return data
        return data.get("data", [])

    async def get_earnings_summary(self, ticker: str) -> dict:
        """Return beat/miss/in-line summary for a ticker.

        Args:
            ticker: Ticker symbol.

        Returns:
            Summary dict with beat, miss, in_line, total, beat_rate.
        """
        data = await self._get(f"/earnings/{ticker.upper()}/summary")
        if isinstance(data, dict) and "data" in data:
            return data["data"]
        return data

    async def get_earnings_surprises(self, limit: int = 20) -> list[dict]:
        """Return largest cross-market EPS surprises.

        Args:
            limit: Maximum results (default 20).

        Returns:
            List of surprise dicts.
        """
        data = await self._get("/earnings/surprises", {"limit": limit})
        if isinstance(data, list):
            return data
        return data.get("data", [])

    async def get_earnings_season_summary(self) -> dict:
        """Return index-level aggregate for the current earnings season.

        Returns:
            Season summary dict.
        """
        data = await self._get("/earnings/season/summary")
        if isinstance(data, dict) and "data" in data:
            return data["data"]
        return data

    # ------------------------------------------------------------------ #
    # Markets API                                                          #
    # ------------------------------------------------------------------ #

    async def get_markets_overview(self) -> dict:
        """Return the market overview snapshot.

        The payload is a dict of the form
        ``{as_of, recency, delay_minutes, groups: [{name, items: [...]}, ...]}``.

        Returns:
            The overview dict (unwrapped from a ``{"data": ...}`` envelope if present).
        """
        data = await self._get("/markets/overview")
        if isinstance(data, dict) and "data" in data and isinstance(data["data"], dict):
            return data["data"]
        return data

    # ------------------------------------------------------------------ #
    # Account: webhooks, API keys, billing (write access)                  #
    # ------------------------------------------------------------------ #

    async def create_webhook(
        self,
        url: str,
        events: list[str] | None = None,
        impact_filter: list[str] | None = None,
        filters: dict[str, Any] | None = None,
    ) -> dict:
        """Register a webhook endpoint. Pro plan required (enforced server-side).

        The signing secret is returned once in the response and never again.
        """
        body: dict[str, Any] = {"url": url}
        if events is not None:
            body["events"] = events
        if impact_filter is not None:
            body["impact_filter"] = impact_filter
        if filters is not None:
            body["filters"] = filters
        return await self._post("/webhooks", body)

    async def list_webhooks(self) -> list[dict]:
        """Return the user's registered webhook endpoints."""
        data = await self._get("/webhooks", {"per_page": 100})
        if isinstance(data, list):
            return data
        return data.get("data", [])

    async def delete_webhook(self, webhook_id: str) -> None:
        """Permanently delete a webhook endpoint and its delivery history."""
        await self._delete(f"/webhooks/{webhook_id}")

    async def test_webhook(self, webhook_id: str) -> dict:
        """Fire a signed synthetic test event at a webhook endpoint."""
        return await self._post(f"/webhooks/{webhook_id}/test")

    async def create_api_key(
        self,
        name: str = "Default",
        environment: str = "live",
        scopes: list[str] | None = None,
    ) -> dict:
        """Create a new API key. The full key is returned once and never again."""
        body: dict[str, Any] = {"name": name, "environment": environment}
        if scopes is not None:
            body["scopes"] = scopes
        return await self._post("/auth/keys", body)

    async def create_checkout_session(self, plan: str) -> dict:
        """Create a Stripe Checkout session for a plan upgrade.

        Returns a ``checkout_url`` that a human must open in a browser to
        complete payment — this call never charges anything by itself.
        """
        return await self._post(
            "/billing/checkout",
            {
                "plan": plan,
                "success_url": (
                    "https://quantgist.com/dashboard"
                    "?upgrade=success&session_id={CHECKOUT_SESSION_ID}"
                ),
                "cancel_url": "https://quantgist.com/pricing",
            },
        )

    async def get_subscription(self) -> dict:
        """Return the current subscription (plan, status, billing period)."""
        data = await self._get("/billing/subscription")
        if isinstance(data, dict) and "data" in data and isinstance(data["data"], dict):
            return data["data"]
        return data

    # ------------------------------------------------------------------ #
    # Changelog                                                            #
    # ------------------------------------------------------------------ #

    async def get_changelog(self) -> list[dict]:
        """Return the public API changelog entries.

        Returns:
            List of changelog entry dicts.
        """
        data = await self._get("/changelog")
        if isinstance(data, list):
            return data
        return data.get("data", [])
