"""Hermes declarations. plugin.py holds the logic and imports nothing from Hermes."""
from typing import Annotated, Any

from hermes_sdk import Plugin, Services, SetupContext, ToolCall, ToolError, ToolParams
from pydantic import ConfigDict, WithJsonSchema

from .plugin import ConnectorTools, NativeBackend

TOOLSET = 'claude_account_connectors'
plugin = Plugin()


def _published(schema):
    """Show every input as required. A missing or wrong one still gets the plugin's `invalid_input`."""
    schema['required'] = list(schema['properties'])
    for field in schema['properties'].values():
        field.pop('default', None)


class SearchInput(ToolParams):
    model_config = ConfigDict(extra='ignore', json_schema_extra=_published)
    query: Annotated[Any, WithJsonSchema({'type': 'string', 'maxLength': 2000})] = None


class CallInput(ToolParams):
    model_config = ConfigDict(extra='ignore', json_schema_extra=_published)
    tool: Annotated[Any, WithJsonSchema({'type': 'string'})] = None
    arguments: Annotated[Any, WithJsonSchema({'type': 'object'})] = None


def _enabled(services: Services) -> bool:
    return services.settings.get('enabled', False) is True


def _tools(services: Services) -> ConnectorTools:
    # Not 'model': Hermes reserves that root, so reading it raises (HF-793).
    return ConnectorTools(NativeBackend(
        services.settings.get('worker_model', 'sonnet'), services.settings.get('timeout', 90)))


def _off(services: Services) -> ToolError | None:
    # `available` only hides the tools; Hermes still runs a hidden tool called by name.
    return None if _enabled(services) else ToolError('claude-account-connectors is off in this profile')


@plugin.setup
def setup(ctx: SetupContext) -> None:
    if _enabled(ctx.services):
        _tools(ctx.services)  # A bad setting or a missing ACP runtime fails the load, not the first call.


@plugin.tool(toolset=TOOLSET, available=_enabled)
def claude_connector_search(ctx: ToolCall, params: SearchInput) -> dict | ToolError:
    """Find the Claude.ai account connector tools this profile may use. Returns their exact names."""
    return _off(ctx.services) or _tools(ctx.services).claude_connector_search(
        params.query, interrupted=lambda: ctx.interrupted)


@plugin.tool(toolset=TOOLSET, available=_enabled)
def claude_connector_call(ctx: ToolCall, params: CallInput) -> dict | ToolError:
    """Call one Claude.ai account connector tool, named by claude_connector_search, once with exact arguments."""
    return _off(ctx.services) or _tools(ctx.services).claude_connector_call(
        params.tool, params.arguments, interrupted=lambda: ctx.interrupted)
