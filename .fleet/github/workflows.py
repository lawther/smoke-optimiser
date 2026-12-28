# Fleet-managed copy of fleet payload/github/workflows.py. Do not edit it here:
#      edit it there, then run `just sync` in fleet.
"""The GitHub Actions workflows a repo tracks, read into models the checks beside this file judge.

A library for the workflow checks in `.fleet/github/`, so each reads a workflow the same way.
"""

from __future__ import annotations

import importlib
import pathlib
import subprocess
import sys
from typing import NamedTuple

import pydantic
import yaml

# Importing a sibling would otherwise leave a __pycache__ beside the delivered copies, an
# untracked directory in .fleet/ that nothing owns.
sys.dont_write_bytecode = True
_HERE = pathlib.Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
actions_refs = importlib.import_module("actions_refs")

# YAML 1.1, which PyYAML reads, takes an unquoted `on` key as the boolean true.
_ON_KEYS = ("on", True)


class Model(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(extra="ignore", frozen=True, populate_by_name=True)


class Filter(Model):
    branches: list[str] = []
    tags: list[str] = []

    @property
    def tags_only(self) -> bool:
        return bool(self.tags) and not self.branches

    def includes(self, branch: str) -> bool:
        return not self.branches or branch in self.branches


class Step(Model):
    condition: str | bool = pydantic.Field(default="", alias="if")
    run: str = ""
    uses: str = ""
    env: dict[str, object] | str = {}
    inputs: dict[str, object] = pydantic.Field(default={}, alias="with")
    continue_on_error: bool | str = pydantic.Field(default=False, alias="continue-on-error")


class Job(Model):
    needs: list[str] = []
    condition: str | bool = pydantic.Field(default="", alias="if")
    uses: str = ""
    secrets: dict[str, object] | str = {}
    permissions: dict[str, str] | str = {}
    env: dict[str, object] | str = {}
    steps: list[Step] = []
    continue_on_error: bool | str = pydantic.Field(default=False, alias="continue-on-error")

    @pydantic.field_validator("needs", mode="before")
    @classmethod
    def _one_need_is_a_list(cls, value: object) -> object:
        return [value] if isinstance(value, str) else value

    @property
    def sets_permissions(self) -> bool:
        """True if the job declares its own permissions, which replace the workflow's."""
        return "permissions" in self.model_fields_set


class Workflow(Model):
    triggers: dict[str, Filter] = {}
    permissions: dict[str, str] | str = {}
    env: dict[str, object] | str = {}
    jobs: dict[str, Job] = {}

    @pydantic.field_validator("triggers", mode="before")
    @classmethod
    def _every_spelling_is_a_mapping(cls, value: object) -> object:
        if isinstance(value, str):
            return {value: {}}
        if isinstance(value, list):
            return {event: {} for event in value}
        if isinstance(value, dict):
            return {event: config or {} for event, config in value.items()}
        return value


_DOCUMENT = pydantic.TypeAdapter(dict[object, object])


class Problem(NamedTuple):
    path: pathlib.PurePosixPath
    message: str


class Parsed(NamedTuple):
    path: pathlib.PurePosixPath
    workflow: Workflow
    text: str


class Found(NamedTuple):
    """A repo's workflows, and a problem for each file that could not be read as one."""

    workflows: list[Parsed]
    problems: list[Problem]


class GitError(Exception):
    """git could not list the repo's tracked files."""


def tracked_files(root: pathlib.Path) -> list[str]:
    """The paths git tracks in the repo at `root`."""
    completed = subprocess.run(["git", "-C", str(root), "ls-files"], capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        message = f"git cannot list the files in {root}: {completed.stderr.strip()}"
        raise GitError(message)
    return completed.stdout.splitlines()


def parse(text: str) -> Workflow:
    """A workflow file's contents. Raises `ValueError` when it is not a workflow."""
    try:
        document = _DOCUMENT.validate_python(yaml.safe_load(text))
        triggers = next((document[key] for key in _ON_KEYS if key in document), {})
        fields = {key: document[key] for key in ("permissions", "env", "jobs") if key in document}
        return Workflow.model_validate({"triggers": triggers, **fields})
    except pydantic.ValidationError as error:
        problem = error.errors()[0]
        message = f"{'.'.join(str(part) for part in problem['loc'])}: {problem['msg']}"
        raise ValueError(message) from None


def read(root: pathlib.Path) -> Found:
    """Every workflow the repo at `root` tracks. Raises `GitError` when git cannot list them."""
    found = Found([], [])
    for path in actions_refs.workflow_files(tracked_files(root)):
        text = (root / str(path)).read_text(encoding="utf-8")
        try:
            found.workflows.append(Parsed(path, parse(text), text))
        except (yaml.YAMLError, ValueError) as error:
            found.problems.append(Problem(path, f"cannot be read as a workflow: {error}"))
    return found
