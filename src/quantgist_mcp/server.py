"""QuantGist MCP server — exposes macro event tools to Claude and AI agents."""
from __future__ import annotations

import asyncio
import json
import os
from datetime import date, datetime
from typing import Any

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from quantgist_mcp import discovery
from quantgist_mcp.api import BASE_URL, QuantGistAPI, QuantGistAPIError
from quantgist_mcp.formatters import (
    format_api_key_created,
    format_calendar,
    format_checkout_session,
    format_earnings_list,
    format_event_detail,
    format_event_list,
    format_markets_overview,
    format_subscription,
    format_webhook_created,
    format_webhook_list,
)

# ---------------------------------------------------------------------------
# Server instance
# ---------------------------------------------------------------------------

server = Server("quantgist")

# ---------------------------------------------------------------------------
# Tool schemas
# ---------------------------------------------------------------------------

_IMPACT_ENUM = {
    "type": "string",
    "enum": ["high", "medium", "low", "all"],
    "description": "Filter by impact level. Use 'all' for no filter.",
}

TOOLS: list[types.Tool] = [
    types.Tool(
        name="get_upcoming_events",
        description=(
            "Get macro-economic events scheduled in the next N hours. "
            "Use this to find out what news/data releases are coming up that could move markets."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "hours": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 168,
                    "default": 24,
                    "description": "How many hours ahead to look (1–168). Default: 24.",
                },
                "impact": {
                    **_IMPACT_ENUM,
                    "default": "high",
                },
            },
            "required": [],
        },
    ),
    types.Tool(
        name="get_events_range",
        description=(
            "Get economic events within a specific date range, optionally filtered by "
            "country, impact level, or trading symbol."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "from_date": {
                    "type": "string",
                    "description": "Start date or datetime in ISO 8601 format (e.g. '2025-01-15' or '2025-01-15T00:00:00Z').",
                },
                "to_date": {
                    "type": "string",
                    "description": "End date or datetime in ISO 8601 format.",
                },
                "country": {
                    "type": "string",
                    "description": "Optional 2-letter country code (e.g. 'US', 'GB', 'EU').",
                },
                "impact": {
                    **_IMPACT_ENUM,
                    "default": "all",
                },
                "symbol": {
                    "type": "string",
                    "description": "Optional trading symbol to filter events (e.g. 'XAUUSD', 'EURUSD', 'US30').",
                },
            },
            "required": ["from_date", "to_date"],
        },
    ),
    types.Tool(
        name="get_economic_calendar",
        description=(
            "Get the full economic calendar for a specific date, grouped by time. "
            "Useful for planning trading sessions or showing the day's schedule."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "date": {
                    "type": "string",
                    "description": "ISO date to fetch (e.g. '2025-01-15'). Defaults to today (UTC).",
                },
                "impact": {
                    **_IMPACT_ENUM,
                    "default": "high",
                },
            },
            "required": [],
        },
    ),
    types.Tool(
        name="get_event_detail",
        description=(
            "Get full details for a specific economic event by its ID, "
            "including actual/forecast/previous values and affected symbols."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "event_id": {
                    "type": "string",
                    "description": "The unique event ID returned by other tools.",
                },
            },
            "required": ["event_id"],
        },
    ),
    types.Tool(
        name="get_earnings_upcoming",
        description=(
            "Get the next upcoming earnings reports across all tickers, ordered by report date. "
            "Use this to see which companies are reporting soon and their EPS/revenue estimates."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "default": 20,
                    "description": "Number of upcoming reports to return (default 20).",
                },
            },
            "required": [],
        },
    ),
    types.Tool(
        name="get_earnings_for_ticker",
        description=(
            "Get earnings history for a specific stock ticker, including EPS estimates vs actuals, "
            "revenue, beat/miss classification, and SEC EDGAR filing links."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "ticker": {
                    "type": "string",
                    "description": "Stock ticker symbol, e.g. 'AAPL', 'MSFT', 'NVDA'.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 10,
                    "description": "Number of historical reports to return (default 10).",
                },
            },
            "required": ["ticker"],
        },
    ),
    types.Tool(
        name="get_earnings_summary",
        description=(
            "Get a beat/miss/in-line summary for a ticker — how many quarters did it beat, miss, "
            "or come in-line with EPS estimates? Includes overall beat rate."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "ticker": {
                    "type": "string",
                    "description": "Stock ticker symbol, e.g. 'AAPL'.",
                },
            },
            "required": ["ticker"],
        },
    ),
    types.Tool(
        name="get_earnings_surprises",
        description=(
            "Get the largest EPS surprises across the market — stocks that significantly beat or "
            "missed analyst estimates in their most recent earnings report."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 20,
                    "description": "Number of top surprises to return (default 20).",
                },
            },
            "required": [],
        },
    ),
    types.Tool(
        name="get_earnings_season_summary",
        description=(
            "Get the index-level summary of the current earnings season — total reports, "
            "overall beat rate, average EPS surprise, and season label (e.g. 'Q1 2025')."
        ),
        inputSchema={
            "type": "object",
            "properties": {},
            "required": [],
        },
    ),
    types.Tool(
        name="get_markets_overview",
        description=(
            "Get end-of-day quotes for major market indices and instruments "
            "(S&P 500, Nasdaq, Dow Jones, gold, oil, etc.). "
            "Useful for a quick snapshot of overall market conditions."
        ),
        inputSchema={
            "type": "object",
            "properties": {},
            "required": [],
        },
    ),
    # ---- Discovery / help tools (read-only, no API key required) ----
    types.Tool(
        name="get_pricing",
        description=(
            "Get QuantGist plans, prices, and feature gates (free → enterprise) plus the "
            "Bot Usage Add-On. No API key needed — use it to help a user choose a plan."
        ),
        inputSchema={"type": "object", "properties": {}, "required": []},
    ),
    types.Tool(
        name="get_limits",
        description=(
            "Get per-plan caps: daily/monthly request quotas, history window, data delay, "
            "WebSocket connections, watchlists, and rate-limit behaviour. No API key needed."
        ),
        inputSchema={"type": "object", "properties": {}, "required": []},
    ),
    types.Tool(
        name="recommend_endpoint",
        description=(
            "Given a natural-language use case (e.g. 'no-trade windows', 'earnings beat rate', "
            "'unscheduled news risk'), recommend the best QuantGist REST endpoint and MCP tool. "
            "No API key needed."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "use_case": {
                    "type": "string",
                    "description": "What the agent/bot is trying to do, in plain language.",
                },
            },
            "required": ["use_case"],
        },
    ),
    types.Tool(
        name="get_status",
        description=(
            "Check QuantGist API reachability and point to the public status page. "
            "No API key needed."
        ),
        inputSchema={"type": "object", "properties": {}, "required": []},
    ),
    types.Tool(
        name="estimate_usage_cost",
        description=(
            "Estimate which plan fits a given request volume and flag overage / Bot Usage "
            "Add-On considerations before running a workflow. No API key needed."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "requests_per_day": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Expected API requests per day.",
                },
                "plan": {
                    "type": "string",
                    "description": "Optional current plan to check against "
                    "(free | starter | pro | team | enterprise).",
                },
            },
            "required": ["requests_per_day"],
        },
    ),
    # ---- Account tools (webhooks, API keys, billing) ----
    # Mutating tools require confirm=true. Without it they make NO API call and
    # return a preview describing exactly what would happen — the agent must get
    # explicit user approval before re-running with confirm=true.
    types.Tool(
        name="get_subscription",
        description=(
            "Get the authenticated account's current QuantGist subscription: plan, "
            "status, and billing period. Use before attempting webhook creation "
            "(Pro required) or suggesting an upgrade."
        ),
        inputSchema={"type": "object", "properties": {}, "required": []},
    ),
    types.Tool(
        name="list_webhooks",
        description=(
            "List the account's registered webhook endpoints (URL, subscribed "
            "event types, active state). Requires the Pro plan or higher."
        ),
        inputSchema={"type": "object", "properties": {}, "required": []},
    ),
    types.Tool(
        name="create_webhook",
        description=(
            "Register an HTTPS webhook endpoint to receive QuantGist event "
            "deliveries (HMAC-signed). Requires the Pro plan or higher. "
            "MUTATING: call with confirm=false (or omitted) first to preview, "
            "then re-run with confirm=true after the user approves. The signing "
            "secret is returned once only."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "HTTPS URL that will receive event POST requests.",
                },
                "events": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": ["*"],
                    "description": (
                        "Event types to subscribe to. '*' = all. Supported: "
                        "'economic_release', 'earnings', 'earnings.scheduled', "
                        "'earnings.confirmed', 'earnings.reported', "
                        "'earnings.surprise', 'news.radar.breaking'."
                    ),
                },
                "impact_filter": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["high", "medium", "low"]},
                    "description": (
                        "Optional impact-level filter; only events with these "
                        "impact levels are delivered. Example: [\"high\"]."
                    ),
                },
                "confirm": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Must be true to actually create the webhook. False "
                        "returns a preview without calling the API."
                    ),
                },
            },
            "required": ["url"],
        },
    ),
    types.Tool(
        name="delete_webhook",
        description=(
            "Permanently delete a webhook endpoint and its delivery history. "
            "MUTATING and DESTRUCTIVE: requires confirm=true; without it, "
            "returns a preview and makes no API call."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "webhook_id": {
                    "type": "string",
                    "description": "Webhook endpoint ID (from list_webhooks).",
                },
                "confirm": {
                    "type": "boolean",
                    "default": False,
                    "description": "Must be true to actually delete.",
                },
            },
            "required": ["webhook_id"],
        },
    ),
    types.Tool(
        name="test_webhook",
        description=(
            "Send a signed synthetic test event to a webhook endpoint to verify "
            "the consumer is reachable and signature verification works. Safe to "
            "run — delivers only a test payload."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "webhook_id": {
                    "type": "string",
                    "description": "Webhook endpoint ID (from list_webhooks).",
                },
            },
            "required": ["webhook_id"],
        },
    ),
    types.Tool(
        name="create_api_key",
        description=(
            "Create a new QuantGist API key, optionally scoped to specific "
            "capabilities. MUTATING: requires confirm=true; without it, returns "
            "a preview and makes no API call. The full key is returned once only "
            "— store it in an env var or secrets manager, never in committed files."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "default": "Agent key",
                    "description": "Human-readable label (e.g. 'Trading bot', 'CI').",
                },
                "environment": {
                    "type": "string",
                    "enum": ["live", "test"],
                    "default": "live",
                    "description": "'live' for production data, 'test' for sandbox.",
                },
                "scopes": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": [
                            "*",
                            "events:read",
                            "calendar:read",
                            "webhooks:manage",
                            "usage:read",
                            "watchlists:manage",
                        ],
                    },
                    "default": ["*"],
                    "description": (
                        "Allowed scopes. Prefer least privilege (e.g. "
                        "['events:read'] for a read-only bot) over ['*']."
                    ),
                },
                "confirm": {
                    "type": "boolean",
                    "default": False,
                    "description": "Must be true to actually create the key.",
                },
            },
            "required": [],
        },
    ),
    types.Tool(
        name="create_checkout_session",
        description=(
            "Create a Stripe Checkout session to upgrade the account's plan "
            "(starter | pro | team). THIS TOOL NEVER CHARGES ANYTHING — it "
            "returns a Stripe-hosted checkout URL that a human must open in a "
            "browser and complete; no card data ever passes through this tool or "
            "QuantGist's API. MUTATING: requires confirm=true; without it, "
            "returns a preview. After getting the URL, present it to the user "
            "and stop."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "plan": {
                    "type": "string",
                    "enum": ["starter", "pro", "team"],
                    "description": "Target plan to upgrade to.",
                },
                "confirm": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Must be true to actually create the checkout session. "
                        "Only set after the user explicitly approved the upgrade."
                    ),
                },
            },
            "required": ["plan"],
        },
    ),
]

# Human-readable titles + behavioural annotations. Most tools are read-only (they
# only fetch data); the account tools below mutate state and are annotated
# accordingly, plus gated behind an explicit confirm=true parameter. Surfacing
# these hints is MCP best practice and lets clients/registries reason about safety.
_TOOL_TITLES: dict[str, str] = {
    "get_upcoming_events": "Upcoming Economic Events",
    "get_events_range": "Economic Events by Date Range",
    "get_economic_calendar": "Economic Calendar (by day)",
    "get_event_detail": "Economic Event Detail",
    "get_earnings_upcoming": "Upcoming Earnings Reports",
    "get_earnings_for_ticker": "Earnings History by Ticker",
    "get_earnings_summary": "Earnings Beat/Miss Summary",
    "get_earnings_surprises": "Top EPS Surprises",
    "get_earnings_season_summary": "Earnings Season Summary",
    "get_markets_overview": "Markets Overview",
    "get_pricing": "QuantGist Pricing & Plans",
    "get_limits": "Plan Limits & Rate Limiting",
    "recommend_endpoint": "Recommend an Endpoint/Tool",
    "get_status": "API Status",
    "estimate_usage_cost": "Estimate Usage & Plan Fit",
    "get_subscription": "Current Subscription",
    "list_webhooks": "List Webhook Endpoints",
    "create_webhook": "Create Webhook Endpoint",
    "delete_webhook": "Delete Webhook Endpoint",
    "test_webhook": "Test Webhook Delivery",
    "create_api_key": "Create API Key",
    "create_checkout_session": "Create Checkout Session (human completes payment)",
}

# Mutating account tools: not read-only, gated behind confirm=true.
_WRITE_TOOLS = {
    "create_webhook",
    "delete_webhook",
    "test_webhook",
    "create_api_key",
    "create_checkout_session",
}
_DESTRUCTIVE_TOOLS = {"delete_webhook"}

# Output schemas. Each tool also returns machine-readable `structuredContent` matching
# these. Item shapes are left as open objects (records carry many optional, often-null
# fields) — the wrapper (array + count) is what callers iterate on.
_ITEM = {"type": "object", "additionalProperties": True}


def _list_out(key: str) -> dict:
    return {
        "type": "object",
        "properties": {key: {"type": "array", "items": _ITEM}, "count": {"type": "integer"}},
        "required": [key, "count"],
    }


_OPEN_OBJECT = {"type": "object", "additionalProperties": True}

_OUTPUT_SCHEMAS: dict[str, dict] = {
    "get_upcoming_events": _list_out("events"),
    "get_events_range": _list_out("events"),
    "get_economic_calendar": {
        "type": "object",
        "properties": {
            "date": {"type": "string"},
            "events": {"type": "array", "items": _ITEM},
            "count": {"type": "integer"},
            "returned_count": {"type": "integer"},
            "total_count": {"type": ["integer", "null"]},
            "truncated": {"type": "boolean"},
            "coverage": _OPEN_OBJECT,
            "warnings": {"type": "array", "items": {"type": "string"}},
            "schema_version": {"type": ["string", "null"]},
        },
        "required": ["date", "events", "count", "truncated", "warnings"],
    },
    "get_event_detail": _OPEN_OBJECT,
    "get_earnings_upcoming": _list_out("earnings"),
    "get_earnings_for_ticker": _list_out("earnings"),
    "get_earnings_summary": _OPEN_OBJECT,
    "get_earnings_surprises": _list_out("earnings"),
    "get_earnings_season_summary": _OPEN_OBJECT,
    "get_pricing": _OPEN_OBJECT,
    "get_limits": _OPEN_OBJECT,
    "recommend_endpoint": _OPEN_OBJECT,
    "get_status": _OPEN_OBJECT,
    "estimate_usage_cost": _OPEN_OBJECT,
    "get_markets_overview": {
        "type": "object",
        "properties": {
            "as_of": {"type": "string"},
            "recency": {"type": "string"},
            "delay_minutes": {"type": "integer"},
            "groups": {"type": "array", "items": _ITEM},
        },
        "additionalProperties": True,
    },
    "get_subscription": _OPEN_OBJECT,
    "list_webhooks": _list_out("webhooks"),
    "create_webhook": _OPEN_OBJECT,
    "delete_webhook": _OPEN_OBJECT,
    "test_webhook": _OPEN_OBJECT,
    "create_api_key": _OPEN_OBJECT,
    "create_checkout_session": _OPEN_OBJECT,
}

for _tool in TOOLS:
    _tool.title = _TOOL_TITLES.get(_tool.name)
    _tool.outputSchema = _OUTPUT_SCHEMAS.get(_tool.name)
    _is_write = _tool.name in _WRITE_TOOLS
    _tool.annotations = types.ToolAnnotations(
        title=_TOOL_TITLES.get(_tool.name),
        readOnlyHint=not _is_write,
        destructiveHint=_tool.name in _DESTRUCTIVE_TOOLS,
        idempotentHint=not _is_write,
        openWorldHint=True,
    )

# ---------------------------------------------------------------------------
# Tool list handler
# ---------------------------------------------------------------------------


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return TOOLS


# This server exposes tools only. Registering empty resource/prompt list handlers
# makes resources/list and prompts/list return [] instead of "method not found",
# which keeps client/registry capability scans (e.g. Smithery) warning-free.
@server.list_resources()
async def list_resources() -> list[types.Resource]:
    return []


@server.list_prompts()
async def list_prompts() -> list[types.Prompt]:
    return []


# ---------------------------------------------------------------------------
# Tool call handler
# ---------------------------------------------------------------------------


def _error_result(error: str, detail: str, **extra: Any) -> types.CallToolResult:
    """Build an isError result. Returned as CallToolResult so it bypasses the
    outputSchema validation that applies to successful structured results."""
    payload = {"error": error, "detail": detail, **extra}
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(payload, indent=2))],
        isError=True,
    )


@server.call_tool()
async def call_tool(
    name: str, arguments: dict
) -> tuple[list[types.TextContent], dict[str, Any]] | types.CallToolResult:
    """Dispatch MCP tool calls. Returns (text content, structured content) on success."""
    try:
        text, structured = await _dispatch(name, arguments)
        return [types.TextContent(type="text", text=text)], structured
    except QuantGistAPIError as exc:
        extra: dict[str, Any] = {"status_code": exc.status_code}
        if exc.status_code == 401:
            extra["hint"] = (
                "The API key is missing, invalid, or revoked. Get a free key at "
                "https://quantgist.com/signup, then update the connector's "
                "X-API-Key header (or Authorization: Bearer token, or ?apiKey= "
                "query parameter). The quantgist-setup skill can walk through "
                "account creation."
            )
        elif exc.status_code == 403:
            detail_lower = str(exc.detail).lower()
            if "plan" in detail_lower:
                extra["hint"] = (
                    "This feature requires a higher plan. Use get_pricing to "
                    "compare plans and create_checkout_session to upgrade — a "
                    "human completes payment via the returned Stripe URL."
                )
            elif "scope" in detail_lower:
                extra["hint"] = (
                    "Your API key lacks the required scope. Create a key with "
                    "the right scopes via create_api_key or in the dashboard at "
                    "https://quantgist.com/dashboard/keys."
                )
        return _error_result("api_error", exc.detail, **extra)
    except ValueError as exc:
        return _error_result("invalid_input", str(exc))
    except Exception as exc:  # noqa: BLE001
        return _error_result("internal_error", str(exc))


# ---------------------------------------------------------------------------
# Individual tool implementations
# ---------------------------------------------------------------------------
# Each handler returns a (text, structured) tuple: human-readable text plus a
# JSON-serializable dict matching the tool's outputSchema.


async def _dispatch(name: str, args: dict) -> tuple[str, dict[str, Any]]:
    handlers = {
        "get_upcoming_events": _tool_get_upcoming_events,
        "get_events_range": _tool_get_events_range,
        "get_economic_calendar": _tool_get_economic_calendar,
        "get_event_detail": _tool_get_event_detail,
        # Earnings
        "get_earnings_upcoming": _tool_get_earnings_upcoming,
        "get_earnings_for_ticker": _tool_get_earnings_for_ticker,
        "get_earnings_summary": _tool_get_earnings_summary,
        "get_earnings_surprises": _tool_get_earnings_surprises,
        "get_earnings_season_summary": _tool_get_earnings_season_summary,
        # Markets
        "get_markets_overview": _tool_get_markets_overview,
        # Discovery / help (no API key required)
        "get_pricing": _tool_get_pricing,
        "get_limits": _tool_get_limits,
        "recommend_endpoint": _tool_recommend_endpoint,
        "get_status": _tool_get_status,
        "estimate_usage_cost": _tool_estimate_usage_cost,
        # Account (webhooks, API keys, billing)
        "get_subscription": _tool_get_subscription,
        "list_webhooks": _tool_list_webhooks,
        "create_webhook": _tool_create_webhook,
        "delete_webhook": _tool_delete_webhook,
        "test_webhook": _tool_test_webhook,
        "create_api_key": _tool_create_api_key,
        "create_checkout_session": _tool_create_checkout_session,
    }
    handler = handlers.get(name)
    if handler is None:
        raise ValueError(f"Unknown tool: {name!r}")
    return await handler(args)


async def _tool_get_upcoming_events(args: dict) -> tuple[str, dict[str, Any]]:
    hours = int(args.get("hours", 24))
    impact = str(args.get("impact", "high"))

    if not 1 <= hours <= 168:
        raise ValueError("hours must be between 1 and 168")

    async with QuantGistAPI() as api:
        events = await api.get_upcoming_events(hours=hours, impact=impact)

    impact_label = f" ({impact} impact)" if impact != "all" else ""
    title = f"Upcoming Events — next {hours}h{impact_label}"
    return format_event_list(events, title), {"events": events, "count": len(events)}


async def _tool_get_events_range(args: dict) -> tuple[str, dict[str, Any]]:
    from_date = args.get("from_date")
    to_date = args.get("to_date")
    if not from_date or not to_date:
        raise ValueError("from_date and to_date are required")

    country = args.get("country")
    impact = args.get("impact", "all")
    symbol = args.get("symbol")

    async with QuantGistAPI() as api:
        events = await api.get_events(
            from_time=from_date,
            to_time=to_date,
            impact=impact,
            country=country,
            symbol=symbol,
        )

    parts = [f"{from_date} to {to_date}"]
    if country:
        parts.append(f"country={country}")
    if impact and impact != "all":
        parts.append(f"impact={impact}")
    if symbol:
        parts.append(f"symbol={symbol}")
    title = "Events — " + ", ".join(parts)
    return format_event_list(events, title), {"events": events, "count": len(events)}


async def _tool_get_economic_calendar(args: dict) -> tuple[str, dict[str, Any]]:
    date_str = str(args.get("date", "")).strip()
    if not date_str:
        date_str = date.today().isoformat()

    impact = str(args.get("impact", "high"))

    # Validate date format
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"date must be in YYYY-MM-DD format, got: {date_str!r}")

    async with QuantGistAPI() as api:
        calendar = await api.get_economic_calendar(date=date_str, impact=impact)

    events = calendar.get("events", [])

    return (
        format_calendar(
            events,
            date_str,
            warnings=calendar.get("warnings") or [],
            coverage=calendar.get("coverage") or {},
            truncated=bool(calendar.get("truncated")),
            total_count=calendar.get("total_count"),
        ),
        {
            "date": date_str,
            "events": events,
            "count": len(events),
            "returned_count": calendar.get("returned_count", len(events)),
            "total_count": calendar.get("total_count"),
            "truncated": bool(calendar.get("truncated")),
            "coverage": calendar.get("coverage") or {},
            "warnings": calendar.get("warnings") or [],
            "schema_version": calendar.get("schema_version"),
        },
    )


async def _tool_get_event_detail(args: dict) -> tuple[str, dict[str, Any]]:
    event_id = str(args.get("event_id", "")).strip()
    if not event_id:
        raise ValueError("event_id is required")

    async with QuantGistAPI() as api:
        event = await api.get_event(event_id)

    return format_event_detail(event), event


# ---------------------------------------------------------------------------
# Earnings tool implementations
# ---------------------------------------------------------------------------


async def _tool_get_earnings_upcoming(args: dict) -> tuple[str, dict[str, Any]]:
    limit = int(args.get("limit", 20))
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")

    async with QuantGistAPI() as api:
        events = await api.get_earnings_upcoming(limit=limit)

    text = format_earnings_list(events, f"Upcoming Earnings — next {limit} reports")
    return text, {"earnings": events, "count": len(events)}


async def _tool_get_earnings_for_ticker(args: dict) -> tuple[str, dict[str, Any]]:
    ticker = str(args.get("ticker", "")).strip().upper()
    if not ticker:
        raise ValueError("ticker is required")
    limit = int(args.get("limit", 10))

    async with QuantGistAPI() as api:
        events = await api.get_earnings_for_ticker(ticker, limit=limit)

    text = format_earnings_list(events, f"Earnings History — {ticker}")
    return text, {"earnings": events, "count": len(events)}


async def _tool_get_earnings_summary(args: dict) -> tuple[str, dict[str, Any]]:
    ticker = str(args.get("ticker", "")).strip().upper()
    if not ticker:
        raise ValueError("ticker is required")

    async with QuantGistAPI() as api:
        summary = await api.get_earnings_summary(ticker)

    return json.dumps(summary, indent=2, default=str), summary


async def _tool_get_earnings_surprises(args: dict) -> tuple[str, dict[str, Any]]:
    limit = int(args.get("limit", 20))

    async with QuantGistAPI() as api:
        surprises = await api.get_earnings_surprises(limit=limit)

    text = format_earnings_list(surprises, f"Top {limit} EPS Surprises")
    return text, {"earnings": surprises, "count": len(surprises)}


async def _tool_get_earnings_season_summary(args: dict) -> tuple[str, dict[str, Any]]:
    async with QuantGistAPI() as api:
        summary = await api.get_earnings_season_summary()

    return json.dumps(summary, indent=2, default=str), summary


# ---------------------------------------------------------------------------
# Markets tool implementations
# ---------------------------------------------------------------------------


async def _tool_get_markets_overview(args: dict) -> tuple[str, dict[str, Any]]:
    async with QuantGistAPI() as api:
        overview = await api.get_markets_overview()

    structured = overview if isinstance(overview, dict) else {"groups": overview}
    return format_markets_overview(overview), structured


# ---------------------------------------------------------------------------
# Discovery / help tool implementations (read-only, no API key required)
# ---------------------------------------------------------------------------


async def _tool_get_pricing(args: dict) -> tuple[str, dict[str, Any]]:
    return discovery.get_pricing()


async def _tool_get_limits(args: dict) -> tuple[str, dict[str, Any]]:
    return discovery.get_limits()


async def _tool_recommend_endpoint(args: dict) -> tuple[str, dict[str, Any]]:
    use_case = str(args.get("use_case", "")).strip()
    if not use_case:
        raise ValueError("use_case is required")
    return discovery.recommend_endpoint(use_case)


async def _tool_get_status(args: dict) -> tuple[str, dict[str, Any]]:
    import httpx

    url = f"{BASE_URL}/changelog"  # public, no auth
    reachable = False
    http_code: int | None = None
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url)
            http_code = resp.status_code
            reachable = resp.status_code == 200
    except Exception:  # noqa: BLE001
        reachable = False

    state = "operational" if reachable else "unreachable"
    text = (
        f"**QuantGist API status: {state}**\n"
        f"- Checked: `GET {url}` → {http_code if http_code is not None else 'no response'}\n"
        f"- Status page: {discovery.STATUS_URL}\n"
        f"- Hosted MCP: {BASE_URL.replace('/v1', '')}/mcp"
    )
    structured = {
        "status": state,
        "reachable": reachable,
        "checked_endpoint": url,
        "http_code": http_code,
        "status_page": discovery.STATUS_URL,
    }
    return text, structured


async def _tool_estimate_usage_cost(args: dict) -> tuple[str, dict[str, Any]]:
    requests_per_day = int(args.get("requests_per_day", 0))
    plan = args.get("plan")
    return discovery.estimate_usage_cost(requests_per_day, plan)


# ---------------------------------------------------------------------------
# Account tool implementations (webhooks, API keys, billing)
# ---------------------------------------------------------------------------
# Mutating tools are gated behind confirm=true: without it they make NO API
# call and return a preview so the agent can obtain explicit user approval.


def _confirm_preview(action: str) -> tuple[str, dict[str, Any]]:
    text = (
        f"**Confirmation required — no API call was made.**\n\n"
        f"This will {action}.\n\n"
        "Present this to the user, and re-run the tool with `confirm: true` "
        "only after they explicitly approve."
    )
    return text, {"confirmed": False, "pending_action": action}


async def _tool_get_subscription(args: dict) -> tuple[str, dict[str, Any]]:
    async with QuantGistAPI() as api:
        sub = await api.get_subscription()
    return format_subscription(sub), sub


async def _tool_list_webhooks(args: dict) -> tuple[str, dict[str, Any]]:
    async with QuantGistAPI() as api:
        endpoints = await api.list_webhooks()
    return format_webhook_list(endpoints), {
        "webhooks": endpoints,
        "count": len(endpoints),
    }


async def _tool_create_webhook(args: dict) -> tuple[str, dict[str, Any]]:
    url = str(args.get("url", "")).strip()
    if not url:
        raise ValueError("url is required")
    if not url.startswith("https://"):
        raise ValueError("Webhook URLs must use HTTPS")
    events = args.get("events") or ["*"]
    impact_filter = args.get("impact_filter")

    if not args.get("confirm"):
        detail = f"register a webhook to {url} subscribed to {', '.join(events)}"
        if impact_filter:
            detail += f" (impact filter: {', '.join(impact_filter)})"
        detail += " on your QuantGist account (Pro plan required)"
        return _confirm_preview(detail)

    async with QuantGistAPI() as api:
        endpoint = await api.create_webhook(
            url=url, events=events, impact_filter=impact_filter
        )
    return format_webhook_created(endpoint), endpoint


async def _tool_delete_webhook(args: dict) -> tuple[str, dict[str, Any]]:
    webhook_id = str(args.get("webhook_id", "")).strip()
    if not webhook_id:
        raise ValueError("webhook_id is required")

    if not args.get("confirm"):
        return _confirm_preview(
            f"permanently delete webhook `{webhook_id}` and all its delivery "
            "history — this cannot be undone"
        )

    async with QuantGistAPI() as api:
        await api.delete_webhook(webhook_id)
    text = f"**Webhook `{webhook_id}` deleted.**"
    return text, {"deleted": True, "webhook_id": webhook_id}


async def _tool_test_webhook(args: dict) -> tuple[str, dict[str, Any]]:
    webhook_id = str(args.get("webhook_id", "")).strip()
    if not webhook_id:
        raise ValueError("webhook_id is required")

    async with QuantGistAPI() as api:
        result = await api.test_webhook(webhook_id)

    success = result.get("success")
    status_code = result.get("status_code")
    text = (
        f"**Webhook test delivery — {'succeeded' if success else 'FAILED'}**\n"
        f"- Endpoint: `{webhook_id}`\n"
        f"- Consumer responded: {status_code if status_code is not None else 'no response'}"
    )
    if not success and result.get("response_body"):
        text += f"\n- Response: {str(result['response_body'])[:500]}"
    return text, result


async def _tool_create_api_key(args: dict) -> tuple[str, dict[str, Any]]:
    name = str(args.get("name", "Agent key")).strip() or "Agent key"
    environment = str(args.get("environment", "live"))
    scopes = args.get("scopes") or ["*"]

    if not args.get("confirm"):
        return _confirm_preview(
            f"create a new {environment} API key named '{name}' with scopes "
            f"[{', '.join(scopes)}] on your QuantGist account"
        )

    async with QuantGistAPI() as api:
        key = await api.create_api_key(name=name, environment=environment, scopes=scopes)
    return format_api_key_created(key), key


async def _tool_create_checkout_session(args: dict) -> tuple[str, dict[str, Any]]:
    plan = str(args.get("plan", "")).strip().lower()
    if plan not in {"starter", "pro", "team"}:
        raise ValueError("plan must be one of: starter, pro, team")

    if not args.get("confirm"):
        return _confirm_preview(
            f"create a Stripe Checkout session to upgrade this account to the "
            f"'{plan}' plan. No payment happens in this tool — it returns a "
            "checkout URL a human must open and complete"
        )

    try:
        async with QuantGistAPI() as api:
            result = await api.create_checkout_session(plan)
    except QuantGistAPIError as exc:
        if exc.status_code == 409:
            return (
                f"**Already on the '{plan}' plan** — no checkout needed.",
                {"already_on_plan": True, "plan": plan},
            )
        raise
    return format_checkout_session(result, plan), result


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


async def _run_server() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            server.create_initialization_options(),
        )


def main() -> None:
    """Entry point registered in pyproject.toml."""
    # Validate API key is present at startup so the error is obvious
    if not os.environ.get("QUANTGIST_API_KEY"):
        raise SystemExit(
            "ERROR: QUANTGIST_API_KEY environment variable is not set.\n"
            "Export your API key before starting the server:\n"
            "  export QUANTGIST_API_KEY=qg_live_...\n"
            "Or add it to the 'env' section of your Claude Desktop config."
        )
    asyncio.run(_run_server())


if __name__ == "__main__":
    main()
