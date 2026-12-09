"""Shared, explicit error and decoding contracts for MCP clients."""

import json
from functools import wraps
from typing import Literal

from mcp.server.fastmcp.utilities.func_metadata import FuncMetadata
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel


class ErrorDetail(BaseModel):
    code: Literal["invalid_arguments", "not_found", "backend_unavailable", "timeout",
                  "backend_http_error", "invalid_response", "auth_required", "tool_error",
                  "login_required", "denied", "unavailable", "http_error", "too_large"]
    message: str
    retryable: bool = False
    status_code: int | None = None


class MCPFailure(ValueError):
    def __init__(self, detail: ErrorDetail):
        self.detail = detail
        super().__init__(detail.message)

    def result(self) -> CallToolResult:
        payload = {"error": self.detail.model_dump()}
        return CallToolResult(isError=True, structuredContent=payload,
                              content=[TextContent(type="text", text=json.dumps(payload))])


def guarded_tool(fn):
    """Shared MCP tool wrapper used by every campus server.

    - ``MCPFailure`` becomes a structured ``isError`` result.
    - ``ValueError`` from in-tool argument checks becomes ``invalid_arguments``.
    - Successful dict results are scrubbed of credential-shaped strings; the
      number of redactions is reported as ``redacted_secrets``.
    """
    from .mcp_safety import redact

    @wraps(fn)
    async def wrapped(*args, **kwargs):
        try:
            value = await fn(*args, **kwargs)
        except MCPFailure as exc:
            return exc.result()
        except ValueError as exc:
            return MCPFailure(ErrorDetail(code="invalid_arguments", message=str(exc))).result()
        model = type(value) if isinstance(value, BaseModel) else None
        if model:
            value = value.model_dump(mode="json")
        value, count = redact(value)
        if count and isinstance(value, dict):
            value["redacted_secrets"] = count
        # Revalidate so structured output still matches the declared schema.
        return model.model_validate(value) if model else value
    return wrapped


class _ErrorPassthrough(FuncMetadata):
    """FastMCP validates every CallToolResult against the success outputSchema.

    Typed error results (isError) intentionally carry a different structure, so
    they bypass that success-schema check; success results are still validated.
    """

    def convert_result(self, result):
        if isinstance(result, CallToolResult) and result.isError:
            return result
        return super().convert_result(result)


def allow_error_results(server) -> None:
    """Let typed tools return ``MCPFailure`` results despite a success outputSchema."""
    for tool in server._tool_manager.list_tools():
        if tool.fn_metadata.output_schema is not None:
            tool.fn_metadata = _ErrorPassthrough.model_construct(
                **{k: getattr(tool.fn_metadata, k) for k in FuncMetadata.model_fields})


def decode_result(result) -> dict:
    """Decode SDK results, serialized wire results, or FastMCP direct-call results.

    Error text is never assumed to be JSON. Structured content takes precedence.
    A malformed success raises an explicit failure, never a JSONDecodeError.
    """
    if isinstance(result, tuple) and len(result) == 2:
        result = {"content": result[0], "structuredContent": result[1]}
    elif isinstance(result, list):
        result = {"content": result}
    elif isinstance(result, CallToolResult):
        result = result.model_dump()
    if not isinstance(result, dict):
        raise MCPFailure(ErrorDetail(code="invalid_response", message="Unsupported MCP result."))
    structured = result.get("structuredContent")
    if not result.get("isError") and isinstance(structured, dict):
        return structured
    blocks = result.get("content", [])
    texts = []
    if isinstance(blocks, list):
        for block in blocks:
            text = block.get("text") if isinstance(block, dict) else getattr(block, "text", None)
            if isinstance(text, str):
                texts.append(text)
    if result.get("isError"):
        if isinstance(structured, dict) and isinstance(structured.get("error"), dict):
            try:
                detail = ErrorDetail.model_validate(structured["error"])
            except ValueError:
                detail = ErrorDetail(code="tool_error", message="Malformed structured MCP error.")
        else:
            detail = ErrorDetail(code="tool_error", message="\n".join(texts) or "MCP tool failed.")
        raise MCPFailure(detail)
    try:
        if len(texts) != 1 or len(blocks) != 1:
            raise ValueError("Expected one JSON text block")
        payload = json.loads(texts[0])
        if not isinstance(payload, dict):
            raise ValueError("Expected a JSON object")
        return payload
    except (ValueError, TypeError) as exc:
        raise MCPFailure(ErrorDetail(code="invalid_response", message="Malformed MCP success response.")) from exc
