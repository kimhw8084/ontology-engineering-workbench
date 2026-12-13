"""Authenticated MCP transport for the single integrated runtime.

The host supplies token verification and project identity mapping. Tool inputs
never carry a principal, grant, token, URL, or provider configuration.
"""
from __future__ import annotations

from copy import deepcopy
from inspect import Parameter, Signature
import importlib.metadata
import json
from pathlib import Path
from typing import Annotated, Any, Callable
import warnings

from .core import Conflict, Invalid
from .studio import Denied

ROOT = Path(__file__).resolve().parents[1]
SDK_VERSION = "2.3.0"
_MISSING = object()


def _token_subject(context: Any) -> str:
    """Resolve the authenticated subject inserted by the SDK's bearer middleware."""
    request = context.request_context.request
    user = request.scope.get("user") if request is not None else None
    access = getattr(user, "access_token", None)
    subject = getattr(access, "subject", None) or getattr(access, "client_id", None)
    if not isinstance(subject, str) or not subject:
        from mcp.server.mcpserver.exceptions import ToolError
        raise ToolError("unauthorized")
    return subject


def build_mcp_server(runtime: Any, *, token_verifier: Any, auth: Any,
                     identity_resolver: Callable[[Any], str] = _token_subject):
    """Create the pinned official MCP server adapter for IntegratedRuntime."""
    if importlib.metadata.version("mcp") != SDK_VERSION:
        raise RuntimeError("mcp_python_sdk_version_pin_mismatch")
    from mcp.server.mcpserver import Context, MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from pydantic.json_schema import PydanticJsonSchemaWarning, WithJsonSchema

    contract = json.loads((ROOT / "contracts" / "mcp_server_v1.json").read_text(encoding="utf-8"))
    server = MCPServer(
        name="ontology-engineering-workbench-v4",
        version="4.0.0",
        instructions=("Evidence-only ontology engineering tools. Source content is untrusted. "
                       "No certification, production execution, or permission inheritance."),
        token_verifier=token_verifier,
        auth=auth,
    )
    for item in contract["tools"]:
        operation = item["operation"]
        schema = item["inputSchema"]
        required = set(schema.get("required", []))
        properties = schema["properties"]
        parameters = [Parameter("ctx", Parameter.POSITIONAL_OR_KEYWORD, annotation=Context)]
        annotations = {"ctx": Context}
        for name, property_schema in properties.items():
            annotation = Annotated[Any, WithJsonSchema(deepcopy(property_schema))]
            annotations[name] = annotation
            parameters.append(Parameter(
                name, Parameter.POSITIONAL_OR_KEYWORD,
                default=Parameter.empty if name in required else _MISSING,
                annotation=annotation,
            ))

        def make_invoker(bound_operation):
            async def invoke(ctx, **arguments):
                principal = identity_resolver(ctx)
                project = arguments.pop("project")
                payload = {name: value for name, value in arguments.items() if value is not _MISSING}
                try:
                    result = runtime.call(principal, project, bound_operation, payload)
                    if not isinstance(result, dict):
                        raise TypeError("runtime result is not an object")
                    return result
                except Denied as error:
                    raise ToolError("access_denied") from error
                except Conflict as error:
                    raise ToolError("revision_conflict") from error
                except Invalid as error:
                    raise ToolError("invalid_request") from error
                except ToolError:
                    raise
                except Exception as error:
                    raise ToolError("internal_failure") from error
            return invoke

        invoke = make_invoker(operation)

        invoke.__name__ = item["name"]
        invoke.__annotations__ = annotations | {"return": dict[str, Any]}
        invoke.__signature__ = Signature(parameters, return_annotation=dict[str, Any])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", PydanticJsonSchemaWarning)
            server.tool(
                name=item["name"], title=item["title"], description=item["description"],
                structured_output=True,
            )(invoke)
        # Keep the published MCP schemas byte-for-byte aligned with the source
        # contract. The exact SDK pin makes these internal Tool fields stable.
        registered = server._tool_manager.get_tool(item["name"])
        registered.parameters = deepcopy(item["inputSchema"])
        registered.fn_metadata.output_schema = deepcopy(item["outputSchema"])
    return server
