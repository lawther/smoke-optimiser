#!/usr/bin/env -S uv run --script
# Fleet-managed copy of fleet payload/github/check_no_dependabot.py. Do not edit it here:
#      edit it there, then run `just sync` in fleet.
# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""Fail if this repo tracks a Dependabot configuration file.

The fleet takes no pull requests from Dependabot. Its alerts stay on, and `just update-deps` in
fleet fixes each package an open alert names and reports what it cannot fix. A dependabot.yml
would make Dependabot open version-update pull requests, each of which runs CI. Security updates
are a repository setting, which `just sync` turns off.

This script judges the repo at the working directory, or at the repo root given as its only
argument.
"""

from __future__ import annotations

import argparse
import pathlib
import subprocess
import sys

_CONFIG_FILES = frozenset({".github/dependabot.yml", ".github/dependabot.yaml"})


class GitError(Exception):
    """git could not list the repo's tracked files."""


def tracked_files(root: pathlib.Path) -> list[str]:
    """The paths git tracks in the repo at `root`."""
    completed = subprocess.run(["git", "-C", str(root), "ls-files"], capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        message = f"git cannot list the files in {root}: {completed.stderr.strip()}"
        raise GitError(message)
    return completed.stdout.splitlines()


def config_files(tracked: list[str]) -> list[str]:
    """The Dependabot configuration files among `tracked`."""
    return sorted(path for path in tracked if path in _CONFIG_FILES)


def run(root: pathlib.Path) -> int:
    """Judge the repo at `root`, print what is wrong with it, and return the exit status."""
    try:
        found = config_files(tracked_files(root))
    except GitError as error:
        print(f"FAIL  {root}: {error}")
        return 1
    for path in found:
        print(
            f"FAIL  {path}: the fleet takes no Dependabot pull requests; `git rm {path}`."
            " update-deps in fleet fixes what open Dependabot alerts name."
        )
    if found:
        return 1
    print("ok    no Dependabot configuration file")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", nargs="?", type=pathlib.Path, default=pathlib.Path(), help="repo root (default: .)")
    return run(parser.parse_args().root)


if __name__ == "__main__":
    sys.exit(main())
