from collections.abc import AsyncIterator
from datetime import datetime

import pytest
from mcp import Client
from mcp.types import CallToolResult, TextContent
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from centinel.config import get_settings
from centinel.db.engine import CONNECT_ARGS
from centinel.mcp_server.server import create_server

pytestmark = pytest.mark.anyio

OCTOBER = {"start_date": "2026-10-01", "end_date": "2026-10-31"}


def _text(result: CallToolResult) -> str:
    content = result.content[0]
    assert isinstance(content, TextContent)
    return content.text


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def client(session_factory: sessionmaker[Session]) -> AsyncIterator[Client]:
    async with Client(create_server(session_factory)) as client:
        yield client


async def test_exposes_tools_with_read_only_hints(client: Client):
    tools = {tool.name: tool for tool in (await client.list_tools()).tools}

    read_only = {
        name
        for name, tool in tools.items()
        if tool.annotations and tool.annotations.read_only_hint
    }
    destructive = {
        name
        for name, tool in tools.items()
        if tool.annotations and tool.annotations.destructive_hint
    }
    assert set(tools) == {
        "get_current_time",
        "save_expense",
        "update_expense",
        "delete_expense",
        "attach_receipt",
        "get_spending",
        "compare_spending",
        "list_expenses",
        "search_items",
        "find_merchant",
        "set_merchant_category",
        "list_categories",
        "create_category",
        "list_senders",
        "add_sender",
        "set_sender_kind",
        "remove_sender",
        "list_pending_emails",
        "get_pending_summary",
        "ignore_email",
    }
    assert read_only == {
        "get_current_time",
        "get_spending",
        "compare_spending",
        "list_expenses",
        "search_items",
        "find_merchant",
        "list_categories",
        "list_senders",
    }
    assert destructive == {"update_expense", "delete_expense"}


async def test_saved_expense_shows_up_in_spending(client: Client):
    await client.call_tool(
        "save_expense",
        {
            "data": {
                "amount": "25.50",
                "currency": "PEN",
                "spent_at": "2026-10-10T12:00:00-05:00",
            }
        },
    )

    result = await client.call_tool("get_spending", {"data": OCTOBER})

    assert not result.is_error
    assert result.structured_content == {
        "totals": [{"currency": "PEN", "total": "25.50", "count": 1}],
        "groups": [],
    }


async def test_service_error_reaches_the_model(client: Client):
    result = await client.call_tool(
        "get_spending", {"data": {**OCTOBER, "category": "pets"}}
    )

    assert result.is_error
    assert "Valid categories: food, shopping, transport" in _text(result)


async def test_invalid_input_is_rejected(client: Client):
    result = await client.call_tool("save_expense", {"data": {"amount": "0"}})

    assert result.is_error


async def test_current_time_uses_configured_timezone(client: Client):
    result = await client.call_tool("get_current_time", {})

    now = datetime.fromisoformat(_text(result))
    assert now.utcoffset() == datetime.now(get_settings().timezone).utcoffset()


async def test_unreachable_database_is_reported_to_the_model():
    # Nothing listens on port 1. libpq's shortest timeout keeps the test quick.
    engine = create_engine(
        "postgresql+psycopg://user:secret@127.0.0.1:1/centinel",
        connect_args={**CONNECT_ARGS, "connect_timeout": 2},
    )
    async with Client(create_server(sessionmaker(engine))) as client:
        result = await client.call_tool("get_spending", {"data": OCTOBER})

    assert result.is_error
    assert "The database could not be reached" in _text(result)
    assert "secret" not in _text(result)
