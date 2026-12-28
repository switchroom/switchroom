"""Allowlisted read-only source snapshot tools."""
from __future__ import annotations

from typing import Annotated, Any

from hermes_sdk import Plugin, ToolCall, ToolParams
from pydantic import ConfigDict, Field, WithJsonSchema

from .snapshot import MAX_QUERY_CHARS, MAX_READ_LINES, ReadonlySourceSnapshot


def _nothing() -> None:
    """Default for an argument the model left out. As a factory it stays out of the schema."""


def _advertised(**schema: Any) -> Any:
    """Show the model this schema, but hand over whatever it sent.

    The snapshot checks every value itself and answers with its own refusal code, such as
    ``path_not_allowed``. Typed inputs would replace those codes with a generic argument error.
    """
    return Annotated[Any, Field(default_factory=_nothing), WithJsonSchema(schema)]


def _inputs(*required: str) -> ConfigDict:
    return ConfigDict(
        extra="ignore",
        json_schema_extra={"additionalProperties": False, "required": list(required)},
    )


class ListInputs(ToolParams):
    model_config = _inputs("repository")

    repository: _advertised(type="string")


class ReadInputs(ToolParams):
    model_config = _inputs("repository", "path")

    repository: _advertised(type="string")
    path: _advertised(type="string")
    offset: _advertised(type="integer", minimum=1)
    limit: _advertised(type="integer", minimum=1, maximum=MAX_READ_LINES)


class SearchInputs(ToolParams):
    model_config = _inputs("query")

    query: _advertised(type="string", minLength=1, maxLength=MAX_QUERY_CHARS)
    repository: _advertised(type="string")


plugin = Plugin()


def _snapshot(ctx: ToolCall) -> ReadonlySourceSnapshot:
    roots = ctx.services.settings.get("roots")
    return ReadonlySourceSnapshot(roots if isinstance(roots, dict) else None)


@plugin.tool(toolset="source_snapshot")
def source_list(ctx: ToolCall, inputs: ListInputs) -> dict[str, Any]:
    """List the files in one allowlisted read-only source snapshot."""
    return _snapshot(ctx).list_files(inputs.repository)


@plugin.tool(toolset="source_snapshot")
def source_read(ctx: ToolCall, inputs: ReadInputs) -> dict[str, Any]:
    """Read numbered lines of one text file in an allowlisted read-only source snapshot."""
    return _snapshot(ctx).read_file(
        inputs.repository,
        inputs.path,
        offset=inputs.offset,
        limit=inputs.limit,
    )


@plugin.tool(toolset="source_snapshot")
def source_search(ctx: ToolCall, inputs: SearchInputs) -> dict[str, Any]:
    """Search allowlisted read-only source snapshots for text, ignoring case."""
    return _snapshot(ctx).search(inputs.query, inputs.repository)
