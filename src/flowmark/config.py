"""
TOML config file loading for Flowmark.

Searches for `.flowmark.toml`, `flowmark.toml`, or `pyproject.toml [tool.flowmark]`
in the current directory and then in each parent. A config key is the long name of a
CLI flag (`list-spacing` for `--list-spacing`). The CLI applies the config as argparse
defaults, so an explicit flag always overrides it.

The `[lint]` table configures `flowmark-lint` instead; `load_lint_config` reads it.

`flowmark-server` reads the same keys from the settings of its editor
(`formatting_settings`, `LintConfig.from_table`), which override the config file as an
explicit flag does.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from flowmark.formats.options import ListSpacing
from flowmark.lint_dependencies import record_path

ConfigValue = int | bool | str | list[str]

type TomlTable = dict[str, TomlTable | ConfigValue]

CONFIG_KEYS: dict[str, type[ConfigValue]] = {
    "width": int,
    "semantic": bool,
    "cleanups": bool,
    "smartquotes": bool,
    "ellipses": bool,
    "list_spacing": str,
    "extend_include": list,
    "exclude": list,
    "extend_exclude": list,
    "files_max_size": int,
    "respect_gitignore": bool,
    "force_exclude": bool,
}

_SECTIONS = ("formatting", "file-discovery")

_LINT_TABLE = "lint"

_CONFIG_FILENAMES = [".flowmark.toml", "flowmark.toml", "pyproject.toml"]


class ConfigError(ValueError):
    """A config file that cannot be read as Flowmark settings."""


def find_config_file(start_dir: Path) -> Path | None:
    """
    Return the first config file in `start_dir` or a parent directory, or `None`.
    Search order per directory: `.flowmark.toml` > `flowmark.toml` >
    `pyproject.toml` (only if it has `[tool.flowmark]`).
    """
    start = start_dir.resolve()
    for directory in [start, *start.parents]:
        for filename in _CONFIG_FILENAMES:
            candidate = directory / filename
            if record_path(candidate).is_file() and _flowmark_table(candidate) is not None:
                return candidate
    return None


def load_config(config_path: Path) -> dict[str, ConfigValue]:
    """
    Read the settings in a config file, keyed by argparse destination. Raises
    `ConfigError`, naming the file, for unparsable TOML, an unknown key, or a
    value of the wrong type.
    """
    return formatting_settings(_required_table(config_path), str(config_path))


def formatting_settings(table: Mapping[str, object], source: str) -> dict[str, ConfigValue]:
    """
    The formatting and file settings of a Flowmark table, keyed by argparse
    destination. `source` names the table in a `ConfigError`.
    """
    flat: dict[str, object] = {}
    for key, value in table.items():
        if key == _LINT_TABLE:
            continue
        if key in _SECTIONS and isinstance(value, dict):
            flat.update(cast(dict[str, object], value))
        else:
            flat[key] = value

    config: dict[str, ConfigValue] = {}
    for key, value in flat.items():
        dest = key.replace("-", "_")
        expected = CONFIG_KEYS.get(dest)
        if expected is None:
            raise ConfigError(f"{source}: unknown config key '{key}'")
        if type(value) is not expected:
            raise ConfigError(f"{source}: config key '{key}' must be {expected.__name__}, not {type(value).__name__}")
        if dest == "list_spacing" and value not in ListSpacing:
            raise ConfigError(f"{source}: config key '{key}' must be one of {', '.join(ListSpacing)}, not '{value}'")
        config[dest] = value
    return config


def _required_table(config_path: Path) -> TomlTable:
    table = _flowmark_table(config_path)
    if table is None:
        raise ConfigError(f"{config_path}: no [tool.flowmark] table")
    return table


def _empty_table() -> dict[str, object]:
    return {}


@dataclass(frozen=True)
class LintConfig:
    """Lint settings: the `[lint]` table of a config file, or what overrides it."""

    rules: dict[str, object] = field(default_factory=_empty_table)
    plugins: tuple[str, ...] = ()
    context: dict[str, object] = field(default_factory=_empty_table)
    max_line_length: int | None = None
    discover_plugins: bool | None = None

    @classmethod
    def from_table(cls, table: Mapping[str, object], source: str) -> LintConfig:
        """
        Read the `lint` table of a Flowmark table. Raises `ConfigError`, naming
        `source`, for an unknown key or a value of the wrong type.
        """
        section = table.get(_LINT_TABLE, {})
        if not isinstance(section, dict):
            raise ConfigError(f"{source}: [lint] must be a table")
        lint = {key.replace("_", "-"): value for key, value in cast(dict[str, object], section).items()}

        def typed[T](key: str, expected: type[T]) -> T | None:
            value = lint.get(key)
            if value is not None and not isinstance(value, expected):
                raise ConfigError(f"{source}: lint key '{key}' must be {expected.__name__}, not {type(value).__name__}")
            return value

        unknown = set(lint) - {
            "rules",
            "plugins",
            "context",
            "max-line-length",
            "discover-plugins",
        }
        if unknown:
            raise ConfigError(f"{source}: unknown lint key '{sorted(unknown)[0]}'")
        plugins = cast(list[object], typed("plugins", list) or [])
        if not all(isinstance(item, str) for item in plugins):
            raise ConfigError(f"{source}: lint key 'plugins' must be a list of strings")
        return cls(
            rules=cast(dict[str, object], typed("rules", dict) or {}),
            plugins=tuple(cast(list[str], plugins)),
            context=cast(dict[str, object], typed("context", dict) or {}),
            max_line_length=typed("max-line-length", int),
            discover_plugins=typed("discover-plugins", bool),
        )

    def overridden_by(self, override: LintConfig) -> LintConfig:
        """
        These settings with those of `override` in their place: a rule and a
        top-level key of the context one by one, the plugins in addition.
        """
        return LintConfig(
            rules=self.rules | override.rules,
            plugins=self.plugins + override.plugins,
            context=self.context | override.context,
            max_line_length=self.max_line_length if override.max_line_length is None else override.max_line_length,
            discover_plugins=self.discover_plugins if override.discover_plugins is None else override.discover_plugins,
        )


def load_lint_config(config_path: Path) -> LintConfig:
    """
    Read the `[lint]` table of a config file. Raises `ConfigError`, naming the
    file, for an unknown key or a value of the wrong type.
    """
    return LintConfig.from_table(_required_table(config_path), str(config_path))


def _flowmark_table(path: Path) -> TomlTable | None:
    """The Flowmark settings in `path`, or `None` for a pyproject.toml without them."""
    try:
        table: TomlTable = tomllib.loads(record_path(path).read_text())
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from e
    if path.name != "pyproject.toml":
        return table
    tool = table.get("tool")
    flowmark = tool.get("flowmark") if isinstance(tool, dict) else None
    return flowmark if isinstance(flowmark, dict) else None
