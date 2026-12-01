#!/usr/bin/env -S uv run --script
# Fleet-managed copy of fleet payload/lint/check_uv_settings.py. Do not edit it here:
#      edit it there, then run `just sync` in fleet.
# /// script
# requires-python = ">=3.14"
# dependencies = [
#     "pydantic>=2.12",
# ]
# ///
"""Fail when a uv project in this repo does not set `[tool.uv] prerelease = "explicit"`.

With the setting, a manual `uv lock` or `uv add` obeys the rule fleet's update-deps applies: a
prerelease is locked only for a package whose own requirement names one. fleet's uv settings
sync writes it, and this check catches what the sync has not reached yet: a new subproject, or a
setting someone changed. It names each tracked pyproject.toml with a `[project]` table that lacks
the setting, and each uv.toml beside such a project that sets another prerelease, because uv
reads that file in place of the pyproject's `[tool.uv]`.

This script judges the repo at the working directory, or at the repo root given as its only
argument.
"""

from __future__ import annotations

import argparse
import pathlib
import subprocess
import sys
import tomllib
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError

PYPROJECT_NAME = "pyproject.toml"
UV_CONFIG_NAME = "uv.toml"
EXPLICIT = "explicit"


class Finding(NamedTuple):
    """One thing wrong with a repo's uv settings: the file it is about and what to do."""

    subject: pathlib.PurePosixPath
    detail: str


class _Uv(BaseModel):
    model_config = ConfigDict(extra="ignore")

    prerelease: str = ""


class _Tool(BaseModel):
    model_config = ConfigDict(extra="ignore")

    uv: _Uv = Field(default_factory=_Uv)


class _Pyproject(BaseModel):
    model_config = ConfigDict(extra="ignore")

    project: dict[str, object] = Field(default_factory=dict)
    tool: _Tool = Field(default_factory=_Tool)

    @property
    def is_project(self) -> bool:
        return "project" in self.model_fields_set


class GitError(Exception):
    """git could not list the repo's tracked files."""


def tracked_files(root: pathlib.Path) -> list[pathlib.PurePosixPath]:
    """The paths git tracks in the repo at `root`."""
    completed = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        message = f"git cannot list the files in {root}: {completed.stderr.strip()}"
        raise GitError(message)
    return sorted(pathlib.PurePosixPath(name) for name in completed.stdout.split("\0") if name)


def _read(path: pathlib.Path) -> dict[str, object] | None:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError, UnicodeDecodeError:
        return None


def judge(root: pathlib.Path) -> list[Finding]:
    """What is wrong with the uv settings of the repo at `root`; empty when nothing."""
    findings: list[Finding] = []
    for path in tracked_files(root):
        if path.name != PYPROJECT_NAME or not (root / path).is_file():
            continue
        document = _read(root / path)
        if document is None:
            findings.append(Finding(path, "not valid TOML"))
            continue
        try:
            parsed = _Pyproject.model_validate(document)
        except ValidationError:
            findings.append(Finding(path, "[project] or [tool.uv] prerelease is not the shape uv reads"))
            continue
        if not parsed.is_project:
            continue
        held = parsed.tool.uv.prerelease
        if held != EXPLICIT:
            findings.append(
                Finding(
                    path, f'[tool.uv] prerelease is {held!r}, not "{EXPLICIT}": run `just sync-uv-settings` in fleet'
                )
            )
        config = path.parent / UV_CONFIG_NAME
        other = _read(root / config) if (root / config).is_file() else {}
        if other is None:
            findings.append(Finding(config, "not valid TOML"))
        elif other.get("prerelease", EXPLICIT) != EXPLICIT:
            findings.append(
                Finding(config, f"sets prerelease = {other['prerelease']!r}, which uv reads in place of [tool.uv]")
            )
    return findings


def run(root: pathlib.Path) -> int:
    """Judge the repo at `root`, print what is wrong with it, and return the exit status."""
    try:
        findings = judge(root)
    except GitError as error:
        print(f"FAIL  {error}")
        return 1
    for finding in findings:
        print(f"FAIL  {finding.subject}: {finding.detail}")
    if findings:
        return 1
    print(f'ok    every uv project sets prerelease = "{EXPLICIT}"')
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", nargs="?", type=pathlib.Path, default=pathlib.Path(), help="repo root (default: .)")
    return run(parser.parse_args().root)


if __name__ == "__main__":
    sys.exit(main())
