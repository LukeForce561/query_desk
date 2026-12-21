"""Plugin system for QueryDesk.

A plugin is a Python module that exposes:
    NAME: str
    DESCRIPTION: str
    PARAMETERS_SCHEMA: dict (JSON Schema for the tool call params)
    def execute(params: dict, context: PluginContext) -> dict: ...

The registry discovers plugins from:
    - query_desk.plugins.builtins (always loaded)
    - ~/.querydesk/plugins/*.py (user plugins)

Plugins are exposed to the LLM as tool calls and dispatched by
AgentRouter just like built-in tools.
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import pandas as pd

logger = logging.getLogger(__name__)


@dataclass
class PluginContext:
    """Read/write context passed to a plugin's execute() call."""

    last_df: pd.DataFrame | None
    last_sql: str | None
    conversation_id: str | None
    store: Any  # ConversationStore (avoid hard import for circular safety)
    extra: dict[str, Any] | None = None


class Plugin(ABC):
    """Base class for all plugins. Subclass and implement execute()."""

    NAME: ClassVar[str] = ""
    DESCRIPTION: ClassVar[str] = ""
    PARAMETERS_SCHEMA: ClassVar[dict] = {"type": "object", "properties": {}, "required": []}

    @abstractmethod
    def execute(self, params: dict, context: PluginContext) -> dict: ...


def _instantiate(module) -> Plugin:
    """Find a Plugin subclass instance in a module, or build one from NAME/DESCRIPTION/execute."""
    for attr_name in dir(module):
        attr = getattr(module, attr_name)
        if isinstance(attr, type) and issubclass(attr, Plugin) and attr is not Plugin:
            return attr()
    # Module-style plugin: module-level NAME/DESCRIPTION/PARAMETERS_SCHEMA/execute function
    name = getattr(module, "NAME", None)
    description = getattr(module, "DESCRIPTION", None)
    schema = getattr(
        module, "PARAMETERS_SCHEMA", {"type": "object", "properties": {}, "required": []}
    )
    execute = getattr(module, "execute", None)
    if not (name and description and callable(execute)):
        raise ValueError(
            f"Plugin module {module.__name__} is missing NAME, DESCRIPTION, or execute()"
        )

    class _ModulePlugin(Plugin):
        NAME = name
        DESCRIPTION = description
        PARAMETERS_SCHEMA = schema

        def execute(self, params, context):
            return execute(params, context)

    return _ModulePlugin()


class PluginRegistry:
    """Holds loaded plugins and exposes tool definitions + dispatch."""

    def __init__(self):
        self._plugins: dict[str, Plugin] = {}
        self._sources: dict[str, str] = {}

    def register(self, plugin: Plugin, source: str = "unknown") -> None:
        if not plugin.NAME:
            raise ValueError("Plugin NAME is required")
        if plugin.NAME in self._plugins:
            logger.info(
                "Plugin '%s' already registered; replacing (source=%s)", plugin.NAME, source
            )
        self._plugins[plugin.NAME] = plugin
        self._sources[plugin.NAME] = source
        logger.info("Registered plugin '%s' from %s", plugin.NAME, source)

    def get(self, name: str) -> Plugin | None:
        return self._plugins.get(name)

    def names(self) -> list[str]:
        return list(self._plugins.keys())

    def tool_definitions(self) -> list[dict]:
        defs = []
        for name, plugin in self._plugins.items():
            defs.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": plugin.DESCRIPTION,
                        "parameters": plugin.PARAMETERS_SCHEMA,
                    },
                }
            )
        return defs

    def execute(self, name: str, params: dict, context: PluginContext) -> dict:
        plugin = self._plugins.get(name)
        if plugin is None:
            return {"success": False, "error": f"Unknown plugin: {name}"}
        try:
            return plugin.execute(params, context)
        except Exception as e:
            logger.exception("Plugin '%s' raised", name)
            return {"success": False, "error": f"Plugin error: {e}"}

    def sources(self) -> dict[str, str]:
        return dict(self._sources)


def load_builtin_plugins() -> list[Plugin]:
    """Load plugins from the builtins subpackage."""
    plugins: list[Plugin] = []
    package_dir = Path(__file__).parent / "builtins"
    for py in sorted(package_dir.glob("*.py")):
        if py.name.startswith("_"):
            continue
        module_name = f"query_desk.plugins.builtins.{py.stem}"
        try:
            module = importlib.import_module(module_name)
            plugins.append(_instantiate(module))
        except Exception:
            logger.exception("Failed to load built-in plugin %s", module_name)
    return plugins


def load_user_plugins(plugins_dir: str | Path) -> list[tuple[Plugin, str]]:
    """Load .py files from `plugins_dir` and return (plugin, path) tuples."""
    plugins_dir = Path(plugins_dir).expanduser()
    if not plugins_dir.is_dir():
        return []
    results: list[tuple[Plugin, str]] = []
    for py in sorted(plugins_dir.glob("*.py")):
        if py.name.startswith("_"):
            continue
        module_name = f"querydesk_user_plugin_{py.stem}"
        try:
            spec = importlib.util.spec_from_file_location(module_name, py)
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
            results.append((_instantiate(module), str(py)))
        except Exception:
            logger.exception("Failed to load user plugin %s", py)
    return results


def build_default_registry(user_plugins_dir: str | Path | None = None) -> PluginRegistry:
    """Construct a registry with built-ins and any user plugins."""
    registry = PluginRegistry()
    for plugin in load_builtin_plugins():
        registry.register(plugin, source=f"built-in:{type(plugin).__module__}")
    if user_plugins_dir is not None:
        for plugin, path in load_user_plugins(user_plugins_dir):
            registry.register(plugin, source=f"user:{path}")
    return registry
