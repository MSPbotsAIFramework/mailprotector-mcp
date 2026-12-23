"""Gating of the explicit-grant tools, write-once behaviour and ambiguous-outcome errors."""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from httpx import ASGITransport

from mailprotector_mcp import runtime
from mailprotector_mcp.api_client import MailprotectorAPIError, MailprotectorClient
from mailprotector_mcp.server import create_app
from mailprotector_mcp.tools.extra import GATED_TOOLS

from .conftest import run_lifespan

BASE = "https://console.mailprotector.com"
ACCEPT = {"Accept": "application/json, text/event-stream", "X-Mailprotector-Auth-Token": "tok"}


async def _rpc(app, method, params=None, extra=None):
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
            headers={**ACCEPT, **(extra or {})},
        )
    text = r.text
    if text.startswith("event:"):
        text = [ln[6:] for ln in text.splitlines() if ln.startswith("data:")][0]
    return json.loads(text)


async def test_gated_tools_hidden_and_refused_without_header() -> None:
    app = create_app()
    async with run_lifespan(app):
        names = {t["name"] for t in (await _rpc(app, "tools/list"))["result"]["tools"]}
        assert not names & set(GATED_TOOLS)
        assert len(names) == 20
        res = await _rpc(app, "tools/call", {"name": "mailprotector_delete_account", "arguments": {"account_id": 1}})
        assert res["result"]["isError"] is True
        assert "Unknown tool" in res["result"]["content"][0]["text"]


async def test_gated_tools_listed_with_header_and_marked() -> None:
    app = create_app()
    async with run_lifespan(app):
        tools = (await _rpc(app, "tools/list", extra={"x-mspbots-explicit-tools": "1"}))["result"]["tools"]
        by = {t["name"]: t for t in tools}
        for name in GATED_TOOLS:
            assert by[name]["_meta"]["requiresExplicitGrant"] is True
            assert "[not yet tested with a live account]" in by[name]["description"]
            assert len(by[name]["description"]) <= 500
        assert by["mailprotector_delete_account"]["annotations"]["destructiveHint"] is True
        assert by["mailprotector_get_invoice"]["annotations"]["readOnlyHint"] is True
        assert by["mailprotector_create_account"]["annotations"]["destructiveHint"] is False
        assert "mailprotector_list_accounts" in by and "_meta" not in by["mailprotector_list_accounts"]


@pytest.fixture
async def client():
    c = MailprotectorClient(auth_token="t", base_url=BASE)
    yield c
    await c.aclose()


WRITES = [
    ("delete_user", lambda c: c.delete_user(user_id=1), "DELETE", "/users/1.xml"),
    ("delete_account", lambda c: c.delete_account(account_id=1), "DELETE", "/accounts/1.xml"),
    ("delete_domain", lambda c: c.delete_domain(domain_id=1), "DELETE", "/domains/1.xml"),
    ("delete_group", lambda c: c.delete_user_group(user_group_id=1), "DELETE", "/user_groups/1.xml"),
    ("create_account", lambda c: c.create_account(name="a"), "POST", "/accounts.xml"),
    ("update_account", lambda c: c.update_account(account_id=1, name="a"), "PUT", "/accounts/1.xml"),
    ("move_domain", lambda c: c.move_domain(domain_id=1, account_id=2), "POST", "/domains/1/move.xml"),
    ("create_group", lambda c: c.create_user_group(domain_id=1, name="g"), "POST", "/domains/1/user_groups.xml"),
    ("import", lambda c: c.import_users(scope_type="domain", scope_id=1, mode=None, users=[{"name": "a"}]), "POST", "/domains/1/import.xml"),
    ("reset_tolerance", lambda c: c.reset_spam_tolerance(scope_type="domain", scope_id=1), "GET", "/domains/1/reset_spam_tolerance.xml"),
    ("create_domain", lambda c: c.create_domain(name="x.com", account_id=None, parent_id=None), "POST", "/domains.xml"),
    ("set_settings", lambda c: c.set_settings(scope_type="domain", scope_id=1, items=[{"name": "a", "value": "b"}]), "POST", "/domains/1/set_settings.xml"),
]


@pytest.mark.parametrize("name,call,method,path", WRITES, ids=[w[0] for w in WRITES])
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, text="boom"),
        httpx.Response(502),
        httpx.Response(302, headers={"Location": "https://elsewhere/"}),
        httpx.Response(200),
        httpx.Response(201),
        httpx.Response(202, content=b" "),
        httpx.Response(200, text="<html>not xml"),
        httpx.Response(200, content=b"<html><body><h1>Service Maintenance</h1></body></html>"),
        httpx.Response(200, content=b"<?xml version='1.0'?><html><body>x</body></html>", headers={"content-type": "text/html"}),
        httpx.Response(200, content=b'<html xmlns="http://www.w3.org/1999/xhtml"><body>x</body></html>'),
        httpx.Response(200, content=b"<errors><error>boom</error></errors>"),
        httpx.TimeoutException("slow"),
        httpx.ConnectError("drop"),
    ],
    ids=["500", "502", "302", "empty200", "empty201", "blank202", "nonxml200", "html200", "html_xml200", "xhtml200", "errors200", "timeout", "disconnect"],
)
@respx.mock
async def test_write_sent_once_and_outcome_unknown(client, name, call, method, path, response) -> None:
    route = respx.route(method=method, url=f"{BASE}{path}").mock(
        side_effect=response if isinstance(response, Exception) else None,
        return_value=None if isinstance(response, Exception) else response,
    )
    with pytest.raises(MailprotectorAPIError) as err:
        await call(client)
    assert route.call_count == 1
    assert err.value.outcome_unknown is True
    assert "may have already been executed" in err.value.message


@respx.mock
async def test_write_429_not_executed_and_retryable(client) -> None:
    route = respx.delete(f"{BASE}/users/1.xml").mock(return_value=httpx.Response(429))
    with pytest.raises(MailprotectorAPIError) as err:
        await client.delete_user(user_id=1)
    assert route.call_count == 1 and err.value.status_code == 429 and not err.value.outcome_unknown
    assert "NOT executed" in err.value.message


@respx.mock
async def test_write_4xx_gives_vendor_reason(client) -> None:
    respx.delete(f"{BASE}/users/1.xml").mock(return_value=httpx.Response(403, text="Forbidden: no access"))
    with pytest.raises(MailprotectorAPIError) as err:
        await client.delete_user(user_id=1)
    assert err.value.status_code == 403 and "no access" in err.value.message and not err.value.outcome_unknown


@respx.mock
async def test_204_is_success(client) -> None:
    respx.delete(f"{BASE}/accounts/1.xml").mock(return_value=httpx.Response(204))
    await client.delete_account(account_id=1)


@respx.mock
async def test_read_still_retries_5xx(client, monkeypatch) -> None:
    async def nosleep(_):
        return None

    monkeypatch.setattr("mailprotector_mcp.api_client.asyncio.sleep", nosleep)
    route = respx.get(f"{BASE}/accounts.xml").mock(
        side_effect=[httpx.Response(503), httpx.Response(200, content=b'<accounts type="array"/>')]
    )
    assert await client.list_accounts(limit=5, offset=0) == []
    assert route.call_count == 2


@respx.mock
async def test_tool_envelope_for_unknown_outcome() -> None:
    from mailprotector_mcp.tools.extra import register
    from mcp.server.fastmcp import FastMCP

    m = FastMCP("t")
    register(m)
    tok = runtime.auth_token_var.set("tok")
    try:
        respx.delete(f"{BASE}/domains/9.xml").mock(return_value=httpx.Response(503))
        out = json.loads((await m.call_tool("mailprotector_delete_domain", {"domain_id": 9}))[0][0].text)
    finally:
        runtime.auth_token_var.reset(tok)
    assert out["error"]["code"] == "outcome_unknown"
    assert out["error"]["retryable"] is False
    assert "may have already been executed" in out["error"]["message"]


@respx.mock
async def test_new_tool_paths_and_bodies(client) -> None:
    r = respx.post(f"{BASE}/accounts.xml").mock(
        return_value=httpx.Response(201, content=b"<account><id>5</id><name>N</name></account>")
    )
    assert (await client.create_account(name="N"))["id"] == 5
    assert b"<name>N</name>" in r.calls.last.request.content
    respx.get(f"{BASE}/invoices/57.xml").mock(
        return_value=httpx.Response(
            200,
            content=b"<invoice><id>57</id><account_id>1</account_id><total>9</total><invoice_lines>"
            b"<invoice_line><id>1</id><name>x</name><cost>1.5</cost><retail>2.5</retail><invoice_lines/></invoice_line>"
            b"</invoice_lines></invoice>",
        )
    )
    inv = await client.get_invoice(57)
    assert inv["invoice_lines"][0]["cost"] == 1.5
    imp = respx.post(f"{BASE}/user_groups/3/import.xml").mock(
        return_value=httpx.Response(200, content=b"<status>1 users added</status>")
    )
    out = await client.import_users(scope_type="user_group", scope_id=3, mode="overwrite", users=[{"name": "a", "password": "p"}])
    assert out == {"status": "1 users added"}
    assert b"<mode>overwrite</mode>" in imp.calls.last.request.content


async def test_password_not_in_logs(caplog) -> None:
    from mailprotector_mcp.logging_config import redact_args

    assert redact_args({"password": "x", "users": [{"password": "y"}]}) == {
        "password": "***redacted***",
        "users": "<list[1]>",
    }


@respx.mock
async def test_bad_body_after_write_is_unknown_outcome(client) -> None:
    respx.post(f"{BASE}/accounts.xml").mock(
        return_value=httpx.Response(201, content=b"<account><id>abc</id></account>")
    )
    with pytest.raises(MailprotectorAPIError) as err:
        await client.create_account(name="N")
    assert err.value.outcome_unknown


@respx.mock
async def test_decoding_error_on_write_is_unknown_outcome(client) -> None:
    respx.delete(f"{BASE}/users/1.xml").mock(side_effect=httpx.DecodingError("bad gzip"))
    with pytest.raises(MailprotectorAPIError) as err:
        await client.delete_user(user_id=1)
    assert err.value.outcome_unknown


@respx.mock
async def test_tolerance_readback_failure_not_retryable(client, monkeypatch) -> None:
    async def nosleep(_):
        return None

    monkeypatch.setattr("mailprotector_mcp.api_client.asyncio.sleep", nosleep)
    respx.post(f"{BASE}/domains/1/spam_tolerance.xml").mock(return_value=httpx.Response(204))
    respx.get(f"{BASE}/domains/1/spam_tolerance.xml").mock(return_value=httpx.Response(503))
    out = await client.set_spam_tolerance(
        scope_type="domain", scope_id=1, possible_spam_min_score=1,
        possible_spam_max_score=2, possible_spam_text_location=None, possible_spam_text=None,
    )
    assert out["status"] == "set"


def test_other_4xx_not_retryable() -> None:
    from mailprotector_mcp.errors import error_for_status

    for st in (408, 409, 418):
        assert json.loads(error_for_status(st, "x"))["error"]["retryable"] is False
    assert json.loads(error_for_status(429, "x"))["error"]["retryable"] is True


@respx.mock
async def test_tolerance_bad_bodies(client) -> None:
    post = respx.post(f"{BASE}/domains/1/spam_tolerance.xml")
    kw = dict(scope_type="domain", scope_id=1, possible_spam_min_score=1, possible_spam_max_score=2,
              possible_spam_text_location=None, possible_spam_text=None)
    post.mock(return_value=httpx.Response(200, content=b"<spam_tolerance><entity_id>abc</entity_id></spam_tolerance>"))
    with pytest.raises(MailprotectorAPIError) as err:
        await client.set_spam_tolerance(**kw)
    assert err.value.outcome_unknown
    post.mock(return_value=httpx.Response(204))
    respx.get(f"{BASE}/domains/1/spam_tolerance.xml").mock(return_value=httpx.Response(200))
    assert (await client.set_spam_tolerance(**kw))["status"] == "set"


@respx.mock
async def test_unexpected_transport_exception_on_write(client) -> None:
    respx.delete(f"{BASE}/users/1.xml").mock(side_effect=httpx.StreamConsumed())
    with pytest.raises(MailprotectorAPIError) as err:
        await client.delete_user(user_id=1)
    assert err.value.outcome_unknown


@respx.mock
async def test_wrong_root_tag_on_write_is_unknown_outcome(client) -> None:
    respx.post(f"{BASE}/accounts.xml").mock(return_value=httpx.Response(200, content=b"<error>x</error>"))
    with pytest.raises(MailprotectorAPIError) as err:
        await client.create_account(name="a")
    assert err.value.outcome_unknown is True


@respx.mock
async def test_html_200_on_old_writes_is_unknown_outcome(client) -> None:
    page = httpx.Response(200, content=b"<html><body>x</body></html>")
    respx.post(f"{BASE}/domains.xml").mock(return_value=page)
    respx.post(f"{BASE}/users/1/move.xml").mock(return_value=page)
    respx.delete(f"{BASE}/users/1.xml").mock(return_value=page)
    for call in (
        lambda: client.create_domain(name="x.com", account_id=None, parent_id=None),
        lambda: client.move_user(user_id=1, user_group_id=2),
        lambda: client.delete_user(user_id=1),
    ):
        with pytest.raises(MailprotectorAPIError) as err:
            await call()
        assert err.value.outcome_unknown is True
