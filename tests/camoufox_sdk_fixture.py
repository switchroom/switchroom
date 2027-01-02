"""A stand-in for ``hermes_sdk`` (and pydantic's two markers) for the camoufox-desktop unit tests.

The source lane has no Hermes installed. This records what the plugin declares and calls it the way Hermes
does. In particular ``Driver.run_wrapper`` keeps Hermes' rule for a wrapper that raises: before the tool ran the
call fails, but after the tool ran the model gets the tool's raw result. The same behaviour against the
real Hermes is proven in ``test_plugin_sdk_camoufox_desktop``.
"""
from __future__ import annotations

import inspect
import os
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Forward:
    value: Any
    lossy: bool = False


@dataclass(frozen=True)
class Return:
    value: Any


@dataclass(frozen=True)
class ToolBlock:
    message: str


@dataclass(frozen=True)
class AddContext:
    content: str


class Unavailable:
    pass


class DownstreamFailed(Exception):
    pass


class _Marker:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.args, self.kwargs = args, kwargs


@dataclass
class Plugin:
    tools: dict[str, tuple[Any, dict]] = field(default_factory=dict)
    hooks: dict[str, Any] = field(default_factory=dict)
    wrappers: dict[str, Any] = field(default_factory=dict)
    sections: list[tuple[str, str]] = field(default_factory=list)
    setups: list[Any] = field(default_factory=list)

    def tool(self, **options: Any):
        return lambda fn: self.tools.setdefault(fn.__name__, (fn, options))[0]

    def on(self, hook: str):
        return lambda fn: self.hooks.setdefault(hook, fn)

    def middleware(self, target: str):
        return lambda fn: self.wrappers.setdefault(target, fn)

    def system_prompt_section(self, section_id: str, content: str) -> None:
        self.sections.append((section_id, content))

    def setup(self, fn: Any) -> Any:
        self.setups.append(fn)
        return fn


def modules() -> dict[str, types.ModuleType]:
    def module(name: str, **attrs: Any) -> types.ModuleType:
        made = types.ModuleType(name)
        made.__dict__.update(attrs)
        return made

    hooks = {name: type(name, (), {}) for name in
             ("Admitted", "SessionClosing", "ToolProposed", "TurnEnded", "TurnInput")}
    space = types.SimpleNamespace
    return {
        "hermes_sdk": module("hermes_sdk", Plugin=Plugin, HookContext=object, ToolCall=object),
        "hermes_sdk.hooks": module(
            "hermes_sdk.hooks", ToolBlock=ToolBlock, AddContext=AddContext, **hooks,
            tool=space(before_call="tool.before_call"), session=space(close="session.close"),
            turn=space(before_start="turn.before_start", end="turn.end"), gateway=space(admitted="gateway.admitted")),
        "hermes_sdk.middleware": module(
            "hermes_sdk.middleware", Forward=Forward, Return=Return, Unavailable=Unavailable,
            DownstreamFailed=DownstreamFailed, MiddlewareContext=object, Next=object, ToolExecution=object,
            tool_execution="tool_execution"),
        "hermes_sdk.services": module("hermes_sdk.services", SetupContext=object),
        "pydantic": module("pydantic", BeforeValidator=_Marker, Field=_Marker),
    }


class Driver:
    """Test-case mixin: calls into ``self.plugin``, the loaded plugin module, as Hermes makes them."""

    plugin: Any

    def start(self, home: Path) -> None:
        """Run the plugin's setup, as Hermes does when it loads the plugin."""
        services = types.SimpleNamespace(profile_home=home, secrets=types.SimpleNamespace(get=os.environ.get))
        for fn in self.plugin.plugin.setups:
            fn(types.SimpleNamespace(services=services))

    def fire(self, hook: str, **event: Any) -> Any:
        fields = dict.fromkeys(("tool_name", "args", "session_id", "task_id", "platform", "message_id"))
        return self.plugin.plugin.hooks[hook](None, types.SimpleNamespace(**{**fields, **event}))

    def before_tool(self, tool_name: str, args: Any = None, session_id: str = "", task_id: str = "") -> str | None:
        """The refusal the model reads, or None when the call may run."""
        block = self.fire("tool.before_call", tool_name=tool_name, args=args, session_id=session_id, task_id=task_id)
        return block and block.message

    def turn_note(self, session_id: str) -> str | None:
        added = self.fire("turn.before_start", session_id=session_id)
        return added and added.content

    def call_tool(self, name: str, args: dict, task_id: str = "") -> str:
        """The declared handler. Argument checks are pydantic's, so a missing one arrives here as None."""
        fn, _ = self.plugin.plugin.tools[name]
        params = list(inspect.signature(fn).parameters.values())[1:]
        given = {p.name: args.get(p.name) for p in params if p.name in args or p.default is p.empty}
        return fn(types.SimpleNamespace(task_id=task_id), **given)

    def run_wrapper(self, tool_name: str, tool: Any, task_id: str = "", args: dict | None = None) -> Any:
        """``tool()`` through the plugin's wrapper: what the model would get."""
        done: list[Forward] = []
        failed: list[Exception] = []

        def next_call() -> Forward:
            try:
                done.append(Forward(tool()))
            except Exception as exc:
                failed.append(exc)
                raise DownstreamFailed(type(exc).__name__) from exc
            return done[-1]

        event = types.SimpleNamespace(tool_name=tool_name, task_id=task_id, args=args or {})
        try:
            answer = self.plugin.plugin.wrappers["tool_execution"](None, event, next_call)
            if answer is not (done[-1] if done else None) and not isinstance(answer, Return):
                raise TypeError("a wrapper returns the Forward it was given, or a Return")
            return answer.value
        except Exception:
            if failed:
                raise failed[0] from None
            if done:
                return done[-1].value
            raise
