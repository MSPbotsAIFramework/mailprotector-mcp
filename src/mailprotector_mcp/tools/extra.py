"""Tools listed and run only for requests carrying the explicit-grant header (see explicit.py)."""

from __future__ import annotations

import json
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP

from ..api_client import MailprotectorClient
from ..errors import error_envelope
from ..runtime import call_api

_MAX_LIMIT = 200
_DEFAULT_LIMIT = 50
_MAX_IMPORT = 500
_UNTESTED = "[not yet tested with a live account]"

GATED_TOOLS = (
    "mailprotector_get_user_group",
    "mailprotector_list_invoices",
    "mailprotector_get_invoice",
    "mailprotector_create_account",
    "mailprotector_update_account",
    "mailprotector_move_domain",
    "mailprotector_create_user_group",
    "mailprotector_import_users",
    "mailprotector_delete_account",
    "mailprotector_delete_domain",
    "mailprotector_delete_user_group",
)

READ = {"readOnlyHint": True, "idempotentHint": True}
WRITE = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False}
DELETE = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False}


def _json(obj: Any) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def _page(key: str, items: list, limit: int, offset: int) -> str:
    more = len(items) >= limit
    out: dict[str, Any] = {key: items, "has_more": more}
    if more:
        out["next_offset"] = offset + len(items)
        out["note"] = f"More may exist: call again with offset={offset + len(items)}."
    return _json(out)


def _need_name(name: str) -> str | None:
    if not name or not name.strip():
        return error_envelope("invalid_argument", "name must not be empty.")
    return None


def register(mcp: FastMCP) -> None:
    @mcp.tool(annotations=READ, meta={"requiresExplicitGrant": True})
    async def mailprotector_get_user_group(user_group_id: int) -> str:
        """Get one user group by id.
        [not yet tested with a live account]

        Args:
            user_group_id: The user group's numeric id.
        """

        async def _call(client: MailprotectorClient) -> str:
            return _json(await client.get_user_group(user_group_id))

        return await call_api(_call)

    @mcp.tool(annotations=READ, meta={"requiresExplicitGrant": True})
    async def mailprotector_list_invoices(
        account_id: int, limit: int = _DEFAULT_LIMIT, offset: int = 0
    ) -> str:
        """List an account's invoices (restricted read: billing amounts, status, terms, notes).
        [not yet tested with a live account]

        Args:
            account_id: The account's numeric id.
            limit: Max invoices (default 50, cap 200).
            offset: Index of the first record; use next_offset to continue.
        """

        limit = max(1, min(limit, _MAX_LIMIT))

        async def _call(client: MailprotectorClient) -> str:
            items = await client.list_invoices(account_id=account_id, limit=limit, offset=offset)
            return _page("invoices", items, limit, offset)

        return await call_api(_call)

    @mcp.tool(annotations=READ, meta={"requiresExplicitGrant": True})
    async def mailprotector_get_invoice(invoice_id: int) -> str:
        """Get one invoice with its line items (restricted read: includes per-line cost and retail prices).
        [not yet tested with a live account]

        Args:
            invoice_id: The invoice's numeric id.
        """

        async def _call(client: MailprotectorClient) -> str:
            return _json(await client.get_invoice(invoice_id))

        return await call_api(_call)

    @mcp.tool(annotations=WRITE, meta={"requiresExplicitGrant": True})
    async def mailprotector_create_account(name: str) -> str:
        """Create a customer account.
        Adds a new account; repeating the call creates a duplicate.
        [not yet tested with a live account]

        Args:
            name: Name of the new account.
        """

        if (bad := _need_name(name)) is not None:
            return bad

        async def _call(client: MailprotectorClient) -> str:
            return _json(await client.create_account(name=name.strip()))

        return await call_api(_call)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True}, meta={"requiresExplicitGrant": True})
    async def mailprotector_update_account(account_id: int, name: str) -> str:
        """Rename an account.
        Overwrites the previous name (not recoverable except by renaming back).
        [not yet tested with a live account]

        Args:
            account_id: The account's numeric id.
            name: New account name.
        """

        if (bad := _need_name(name)) is not None:
            return bad

        async def _call(client: MailprotectorClient) -> str:
            return _json(await client.update_account(account_id=account_id, name=name.strip()))

        return await call_api(_call)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True}, meta={"requiresExplicitGrant": True})
    async def mailprotector_move_domain(domain_id: int, account_id: int) -> str:
        """Move a domain to another account.
        Changes which account the domain (and its billing) belongs to; move it back to undo.
        [not yet tested with a live account]

        Args:
            domain_id: The domain's numeric id.
            account_id: Id of the destination account.
        """

        async def _call(client: MailprotectorClient) -> str:
            await client.move_domain(domain_id=domain_id, account_id=account_id)
            return _json({"status": "moved", "domain_id": domain_id, "account_id": account_id})

        return await call_api(_call)

    @mcp.tool(annotations=WRITE, meta={"requiresExplicitGrant": True})
    async def mailprotector_create_user_group(domain_id: int, name: str) -> str:
        """Create a user group under a domain.
        Repeating the call creates a duplicate.
        [not yet tested with a live account]

        Args:
            domain_id: The domain's numeric id.
            name: Name of the new user group.
        """

        if (bad := _need_name(name)) is not None:
            return bad

        async def _call(client: MailprotectorClient) -> str:
            return _json(await client.create_user_group(domain_id=domain_id, name=name.strip()))

        return await call_api(_call)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True}, meta={"requiresExplicitGrant": True})
    async def mailprotector_import_users(
        scope_type: Literal["domain", "user_group"],
        scope_id: int,
        users: list[dict[str, str]],
        mode: Literal["overwrite", "add"] | None = None,
    ) -> str:
        """Bulk add or update users (matching users are overwritten).
        Overwrite mode may also delete users not in the list (not recoverable).
        [not yet tested with a live account]

        Args:
            scope_type/scope_id: Domain (default user group) or user group to import into.
            users: Items with name (required), password, first_name, last_name. Max 500.
            mode: Vendor import mode; omit to use the vendor default.
        """

        if scope_type not in ("domain", "user_group"):
            return error_envelope("invalid_argument", "scope_type must be 'domain' or 'user_group'.")
        if not users or len(users) > _MAX_IMPORT:
            return error_envelope("invalid_argument", f"users must hold 1 to {_MAX_IMPORT} items.")
        allowed = {"name", "password", "first_name", "last_name"}
        for item in users:
            if not isinstance(item, dict) or not str(item.get("name", "")).strip() or set(item) - allowed:
                return error_envelope(
                    "invalid_argument", "Each user needs a name; allowed keys: " + ", ".join(sorted(allowed))
                )

        async def _call(client: MailprotectorClient) -> str:
            result = await client.import_users(
                scope_type=scope_type, scope_id=scope_id, mode=mode, users=users
            )
            return _json({**result, "submitted": len(users)})

        return await call_api(_call)

    @mcp.tool(annotations=DELETE, meta={"requiresExplicitGrant": True})
    async def mailprotector_delete_account(account_id: int) -> str:
        """Delete an account and ALL domains under it.
        Not recoverable.
        [not yet tested with a live account]

        Args:
            account_id: The account's numeric id.
        """

        async def _call(client: MailprotectorClient) -> str:
            await client.delete_account(account_id=account_id)
            return _json({"status": "deleted", "account_id": account_id})

        return await call_api(_call)

    @mcp.tool(annotations=DELETE, meta={"requiresExplicitGrant": True})
    async def mailprotector_delete_domain(domain_id: int) -> str:
        """Delete a domain.
        Mail for it stops being filtered; not recoverable through this API.
        [not yet tested with a live account]

        Args:
            domain_id: The domain's numeric id.
        """

        async def _call(client: MailprotectorClient) -> str:
            await client.delete_domain(domain_id=domain_id)
            return _json({"status": "deleted", "domain_id": domain_id})

        return await call_api(_call)

    @mcp.tool(annotations=DELETE, meta={"requiresExplicitGrant": True})
    async def mailprotector_delete_user_group(user_group_id: int) -> str:
        """Delete a user group and ALL users in it.
        Not recoverable.
        [not yet tested with a live account]

        Args:
            user_group_id: The user group's numeric id.
        """

        async def _call(client: MailprotectorClient) -> str:
            await client.delete_user_group(user_group_id=user_group_id)
            return _json({"status": "deleted", "user_group_id": user_group_id})

        return await call_api(_call)
