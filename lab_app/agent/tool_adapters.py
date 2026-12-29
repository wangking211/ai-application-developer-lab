"""Connect internal functions, ACL-aware retrieval and configured MCP to ToolRouter."""
import asyncio
from collections.abc import Callable

from lab_app.agent.tool_router import ActorContext, ToolDefinition, ToolRouter
from lab_app.retrieval.models import RetrievalContext


def register_knowledge_tool(router: ToolRouter, retriever, *,
                            name: str = "knowledge_search") -> None:
    def search(actor: ActorContext, query: str, limit: int):
        context = RetrievalContext(tenant_id=actor.tenant_id, user_id=actor.user_id,
                                   roles=actor.roles)
        return retriever.search(query, context, limit=limit)

    router.register(ToolDefinition(
        name, "Search permitted knowledge from the current tenant", search,
        {"query": str, "limit": int}, with_actor=True, allow_idempotency=False))


class MCPToolError(RuntimeError):
    """Remote tool returned an error; its untrusted error content is not logged."""


def register_mcp_tool(router: ToolRouter, *, name: str, server_name: str,
                      remote_tool: str, parameters: dict[str, type],
                      pool_factory: Callable, allowed_tenants: tuple[str, ...],
                      required_roles: tuple[str, ...] = (),
                      risk_level: str = "high", timeout_seconds: float = 30) -> None:
    """Bind one operator-approved remote tool, not the entire discovered catalog.

    The adapter is synchronous for the teaching router. Each invocation opens and
    closes its own stdio pool on the same task; asynchronous servers should call
    the sync router in a worker. Remote endpoints must independently enforce
    resource authorization; this demo only binds tenant-approved endpoints.
    """
    if not server_name or not remote_tool or not allowed_tenants:
        raise ValueError("explicit server, tool and tenant allowlist required")
    if not 0 < timeout_seconds <= 120:
        raise ValueError("MCP timeout must be in (0, 120] seconds")
    tenants = tuple(allowed_tenants)

    async def invoke(args):
        pool = pool_factory()
        try:
            async with asyncio.timeout(timeout_seconds):
                # The pool checks the tool is advertised. Local schema, tenant and
                # approval policy have already been enforced by the router.
                response = await pool.call_tool(server_name, remote_tool, args,
                                                approved=True)
                if response.isError:
                    raise MCPToolError("remote tool failed")
                return response.model_dump(mode="json")
        finally:
            await pool.close_all()

    def handler(actor: ActorContext, **args):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(invoke(args))
        raise RuntimeError("call the synchronous router from a worker thread")

    router.register(ToolDefinition(
        name, f"Configured MCP binding: {name}", handler, parameters,
        required_roles=required_roles, risk_level=risk_level, with_actor=True,
        allowed_tenants=tenants,
        # Read results may change or contain protected data; only the explicit
        # high-risk approval path supports an idempotency key in this sample.
        allow_idempotency=risk_level == "high"))
