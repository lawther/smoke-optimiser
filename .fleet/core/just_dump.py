# Fleet-managed copy of fleet payload/core/just_dump.py. Do not edit it here:
#      edit it there, then run `just sync` in fleet.
"""A repo's justfile, as `just` itself parses it, for the checks that judge what its recipes run.

A library for the checks in `.fleet/`, so each reads a recipe the same way.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pydantic

if TYPE_CHECKING:
    import pathlib

_VARIABLE = "variable"


class JustError(Exception):
    """`just` could not parse the justfile."""


class _Model(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(extra="ignore")


class Dependency(_Model):
    recipe: str


class Recipe(_Model):
    # Each body line is a list of fragments: literal text, or a `{{...}}` interpolation
    # given as a nested expression tree.
    body: list[list[str | list[pydantic.JsonValue]]]
    dependencies: list[Dependency]
    priors: int  # how many of `dependencies` run before the body; the rest follow `&&`
    parameters: list[pydantic.JsonValue] = []


class Alias(_Model):
    target: str


class Assignment(_Model):
    value: pydantic.JsonValue


class Dump(_Model):
    recipes: dict[str, Recipe]
    aliases: dict[str, Alias] = {}
    assignments: dict[str, Assignment] = {}

    def body_text(self, recipe: Recipe) -> str:
        """`recipe`'s body, with each interpolation replaced by the literal text in it and in the variables it names."""
        return "\n".join(
            "".join(
                fragment if isinstance(fragment, str) else self._literals(fragment, frozenset()) for fragment in line
            )
            for line in recipe.body
        )

    def _literals(self, expression: pydantic.JsonValue, seen: frozenset[str]) -> str:
        if isinstance(expression, str):
            return expression
        if not isinstance(expression, list):
            return ""
        match expression:
            case [str(kind), str(name)] if kind == _VARIABLE:
                if name in seen or name not in self.assignments:
                    return ""
                return self._literals(self.assignments[name].value, seen | {name})
        # An operation is its name, then its operands.
        operands = expression[1:] if expression and isinstance(expression[0], str) else expression
        return "".join(self._literals(operand, seen) for operand in operands)


def dump_justfile(justfile: pathlib.Path) -> str:
    """`justfile` as `just` parses it, in its JSON dump format. Raises `JustError` when it cannot."""
    result = subprocess.run(
        ["just", "--justfile", str(justfile), "--dump", "--dump-format", "json"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        message = f"just cannot parse {justfile}: {result.stderr.strip()}"
        raise JustError(message)
    return result.stdout


def read(justfile: pathlib.Path) -> Dump:
    """`justfile`'s recipes, aliases and variables. Raises `JustError` when `just` cannot parse it."""
    return Dump.model_validate_json(dump_justfile(justfile))
