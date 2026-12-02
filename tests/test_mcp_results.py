import asyncio

import httpx
import pytest
from mcp.types import CallToolResult, TextContent

from brightspace_mcp.mcp_results import ErrorDetail, MCPFailure, decode_result
from brightspace_mcp.mcp_server import Backend, create_mcp


@pytest.mark.parametrize("status,code,retryable", [
    (400, "invalid_arguments", False), (422, "invalid_arguments", False),
    (404, "not_found", False), (401, "backend_http_error", False),
    (403, "backend_http_error", False), (429, "backend_unavailable", True),
    (503, "backend_unavailable", True),
])
def test_http_errors_survive_mcp(status, code, retryable):
    async def scenario():
        backend = Backend("http://test", httpx.MockTransport(
            lambda request: httpx.Response(status, text="private upstream diagnostic")))
        result = await create_mcp(backend).call_tool("brightspace_list_courses", {})
        assert result.isError
        with pytest.raises(MCPFailure) as caught:
            decode_result(result)
        assert caught.value.detail.code == code
        assert caught.value.detail.retryable == retryable
        assert caught.value.detail.status_code == status
        assert "private" not in str(caught.value)
    asyncio.run(scenario())


@pytest.mark.parametrize("failure,code", [
    (httpx.ReadTimeout("timeout"), "timeout"),
    (httpx.ConnectError("connection refused"), "backend_unavailable"),
])
def test_transport_errors(failure, code):
    def respond(request):
        raise failure
    async def scenario():
        server = create_mcp(Backend("http://test", httpx.MockTransport(respond)))
        with pytest.raises(MCPFailure) as caught:
            decode_result(await server.call_tool("brightspace_status", {}))
        assert caught.value.detail.code == code
        assert caught.value.detail.retryable
    asyncio.run(scenario())


def test_decoder_checks_errors_before_json_and_prefers_structure():
    text = TextContent(type="text", text="not JSON")
    with pytest.raises(MCPFailure, match="not JSON"):
        decode_result(CallToolResult(isError=True, content=[text]))
    assert decode_result(CallToolResult(content=[text], structuredContent={"items": []})) == {"items": []}
    assert decode_result(([text], {"items": []})) == {"items": []}
    assert decode_result([TextContent(type="text", text='{"items": []}')]) == {"items": []}
    for value in ([text], [], {"content": [{"type": "text", "text": "[]"}]}):
        with pytest.raises(MCPFailure) as caught:
            decode_result(value)
        assert caught.value.detail.code == "invalid_response"
    error = MCPFailure(ErrorDetail(code="not_found", message="Missing item"))
    with pytest.raises(MCPFailure, match="Missing item"):
        decode_result(error.result().model_dump())


def test_lifespan_reuses_and_closes_client_even_on_failure():
    async def scenario():
        backend = Backend("http://test", httpx.MockTransport(lambda request: httpx.Response(200, json={})))
        server = create_mcp(backend)
        with pytest.raises(RuntimeError):
            async with server.settings.lifespan(server):
                client = backend._client
                await backend.get("/first")
                await backend.get("/second")
                assert backend._client is client
                assert not client.is_closed
                raise RuntimeError("shutdown")
        assert client.is_closed
        assert backend._client is None
    asyncio.run(scenario())


def test_invalid_backend_json_is_explicit():
    async def scenario():
        backend = Backend("http://test", httpx.MockTransport(lambda request: httpx.Response(200, text="oops")))
        with pytest.raises(MCPFailure) as caught:
            decode_result(await create_mcp(backend).call_tool("brightspace_status", {}))
        assert caught.value.detail.code == "invalid_response"
    asyncio.run(scenario())


@pytest.mark.parametrize("content", [None, 42, [{"type": "text", "text": 42}]])
def test_decoder_handles_malformed_content(content):
    with pytest.raises(MCPFailure) as caught:
        decode_result({"content": content})
    assert caught.value.detail.code == "invalid_response"
    assert decode_result({"content": content, "structuredContent": {"items": []}}) == {"items": []}
    with pytest.raises(MCPFailure) as caught:
        decode_result({"content": content, "isError": True})
    assert caught.value.detail.code == "tool_error"


def test_recent_changes_rejects_utc_overflow():
    async def scenario():
        def respond(request):
            pytest.fail(f"Invalid timestamps must be rejected before requesting {request.url.path}")

        server = create_mcp(Backend("http://test", httpx.MockTransport(respond)))
        result = await server.call_tool("brightspace_recent_changes", {"since": "0001-01-01T00:00:00+01:00"})
        with pytest.raises(MCPFailure, match="supported UTC date range") as caught:
            decode_result(result)
        assert caught.value.detail.code == "invalid_arguments"

    asyncio.run(scenario())
