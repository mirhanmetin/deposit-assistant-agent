"""The MCP server: tool list, identity binding, refusals, and a real stdio subprocess.

No model and no network: MCP tools are plain function calls on the temporary database.
"""

import json
import os
import subprocess
import sys

import anyio
import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from sqlalchemy import select

from deposit_assistant.agents.session import Session
from deposit_assistant.db import DepositOrder, OrderStatus
from deposit_assistant.mcp_server import (
    PREPARE_DESCRIPTION,
    StartupError,
    build_server,
    session_from_env,
)
from deposit_assistant.rag.ingest import Chunk
from deposit_assistant.tools import documents

TOOLS = {
    "search_documents",
    "get_rate",
    "calculate_deposit_return",
    "list_customer_accounts",
    "get_maturing_deposits",
    "prepare_deposit",
}
READ_TOOLS = TOOLS - {"prepare_deposit"}
IDENTITY_NAMES = {"customer_id", "requested_by", "user_id", "approved_by", "officer_id"}


@pytest.fixture
def server(tools):
    return build_server(tools, Session("C-1001", "C-1001"))


def run(coroutine_function):
    return anyio.run(coroutine_function)


def call(server, name, arguments=None):
    async def go():
        async with Client(server) as client:
            return await client.call_tool(name, arguments or {})

    return run(go)


def listed(server):
    async def go():
        async with Client(server) as client:
            return (await client.list_tools()).tools

    return run(go)


def text(result) -> str:
    return "".join(block.text for block in result.content)


def test_exactly_these_tools_are_exposed(server):
    assert {tool.name for tool in listed(server)} == TOOLS


def test_no_schema_contains_an_identity(server):
    for tool in listed(server):
        assert not IDENTITY_NAMES & set(tool.input_schema.get("properties", {})), tool.name


def test_annotations_and_the_prepare_description(server):
    by_name = {tool.name: tool for tool in listed(server)}
    for name in READ_TOOLS:
        assert by_name[name].annotations.read_only_hint is True, name
    prepare = by_name["prepare_deposit"]
    assert prepare.annotations.read_only_hint is False
    assert prepare.annotations.destructive_hint is False
    assert "PENDING" in prepare.description
    assert "no money moves" in prepare.description
    assert prepare.description == PREPARE_DESCRIPTION


def test_rate_figures_match_the_tool(server, tools):
    result = call(server, "calculate_deposit_return", {"amount": "100000.00", "term_days": 92})

    assert not result.is_error
    assert result.structured_content == tools.calculate_deposit_return("100000.00", 92)


def test_accounts_are_only_the_bound_customers(server):
    result = call(server, "list_customer_accounts")

    assert not result.is_error
    assert "C-1001" in text(result)
    assert "C-1002" not in text(result)


def test_a_client_cannot_name_another_customer(server):
    # Extra arguments are not part of the schema; whatever happens, C-1002 must not appear.
    result = call(server, "list_customer_accounts", {"customer_id": "C-1002"})

    assert "C-1002" not in text(result)


def test_prepare_creates_a_pending_order_and_moves_no_money(server, sessions):
    result = call(server, "prepare_deposit", {"amount": "5000.00", "term_days": 92})

    assert not result.is_error
    with sessions() as db:
        order = db.scalars(select(DepositOrder)).one()
    assert order.status is OrderStatus.PENDING
    assert (order.customer_id, order.requested_by) == ("C-1001", "C-1001")


def test_a_refusal_reaches_the_client_as_an_error_result(server):
    call(server, "prepare_deposit", {"amount": "5000.00", "term_days": 92})
    second = call(server, "prepare_deposit", {"amount": "5000.00", "term_days": 92})

    assert second.is_error
    assert "waiting for approval" in text(second)


def test_search_documents_goes_through_the_retriever(server, monkeypatch):
    chunk = Chunk("Early withdrawal loses interest.", "terms.md", "Early withdrawal")
    monkeypatch.setattr(documents, "search", lambda query, k: [chunk])

    result = call(server, "search_documents", {"query": "early withdrawal"})

    assert not result.is_error
    assert result.structured_content == {"results": [{"source": "terms.md", "text": chunk.text}]}


def test_unknown_customer_refuses_to_start(tools):
    with pytest.raises(StartupError, match="C-9999"):
        build_server(tools, Session("C-9999", "C-9999"))


def test_a_session_needs_a_customer_id_and_user_defaults_to_it():
    with pytest.raises(StartupError, match="MCP_CUSTOMER_ID"):
        session_from_env({})
    with pytest.raises(StartupError):
        session_from_env({"MCP_CUSTOMER_ID": "  "})
    assert session_from_env({"MCP_CUSTOMER_ID": "C-1001"}) == Session("C-1001", "C-1001")
    assert session_from_env({"MCP_CUSTOMER_ID": "C-1001", "MCP_USER_ID": "u1"}) == Session(
        "u1", "C-1001"
    )


def _server_env(db_path, customer_id):
    env = {**os.environ, "DB_PATH": str(db_path), "CHROMA_PATH": str(db_path.parent / "chroma")}
    env.pop("GOOGLE_API_KEY", None)  # nothing here may need a key
    if customer_id is None:
        env.pop("MCP_CUSTOMER_ID", None)
    else:
        env["MCP_CUSTOMER_ID"] = customer_id
    return env


def test_stdio_subprocess_speaks_only_the_protocol(db_path, tmp_path):
    """If anything but protocol messages reached stdout, the client would fail to connect."""
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "deposit_assistant.mcp_server"],
        env=_server_env(db_path, "C-1001"),
    )

    async def go():
        with (tmp_path / "stderr.log").open("w+") as errlog:
            async with Client(stdio_client(params, errlog=errlog)) as client:
                tools = (await client.list_tools()).tools
                accounts = await client.call_tool("list_customer_accounts", {})
            errlog.seek(0)
            return tools, accounts, errlog.read()

    tools, accounts, stderr = run(go)

    assert {tool.name for tool in tools} == TOOLS
    assert "C-1001" in text(accounts)
    assert "serving customer C-1001" in stderr  # logs exist, and they went to stderr


@pytest.mark.parametrize("customer_id", [None, "C-9999"])
def test_subprocess_exits_with_a_message_when_the_customer_is_missing(db_path, customer_id):
    done = subprocess.run(
        [sys.executable, "-m", "deposit_assistant.mcp_server"],
        env=_server_env(db_path, customer_id),
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )

    assert done.returncode != 0
    assert done.stdout == ""
    assert "mcp_server:" in done.stderr


def test_startup_does_not_load_the_embedding_model(db_path):
    code = (
        "import sys, json;"
        "from deposit_assistant.mcp_server import build_server, session_from_env;"
        "from deposit_assistant.tools import BankTools;"
        "build_server(BankTools.from_settings(), session_from_env({'MCP_CUSTOMER_ID': 'C-1001'}));"
        "print(json.dumps(['sentence_transformers' in sys.modules, 'torch' in sys.modules]))"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        env=_server_env(db_path, None),
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout.splitlines()[-1]) == [False, False]
