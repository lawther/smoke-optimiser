#!/usr/bin/env -S uv run --script
# Fleet-managed copy of fleet payload/claude_hooks/require_npm_deps.py. Do not edit it here:
#      edit it there, then run `just sync` in fleet.
# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""PreToolUse(Bash) guard: in an npm-family repo, run npm tooling only after `_npm-deps`.

The synced `_npm-deps` just recipe makes node_modules match package-lock.json, and every
recipe that runs npm tooling depends on it. A command typed straight into the shell does
not: `npx vitest` after a regenerated lockfile tests the packages that happen to be
installed, not the ones the lockfile pins, and passes or fails on the wrong code. Fixing a
dependency bump update-deps could not land is exactly when that happens, and the false green
it gives is what this guards against.

SCOPE. The hook acts only where the justfile found by walking up from the payload's `cwd`
carries the synced NPM_DEPS block, so it is inert in every repo without an npm project and
needs no manifest to tell it which repos those are. The directory holding that justfile is
the repo root, and it bounds what the hook guards: only the repo's own install can drift
from the repo's lockfile, so code run from anywhere outside the root is left alone.

WHAT IS DENIED. A command segment that executes package code from inside the repo root:
`node` running a script that resolves inside the root; a program path through
`node_modules/.bin/` that resolves inside it; `npx`; and `npm` with a subcommand that runs a
package script or binary (`run`, `test`, `start`, `exec` and their aliases). The npm
subcommand is found past `--prefix`, `-C`, `--workspace` and `-w` and their values, so
`npm --prefix app test` is seen as `test`. `npx` and those npm subcommands take their code
from the cwd's install, which is the repo's, unless `--prefix` (or `-C`) names a directory
outside the root; `npx --package` names no install, and npx still prefers a local binary of
the same name, so it does not count. Relative paths resolve against the payload's `cwd`; a
`cd` earlier in the command is not followed, so the absolute path is the way to run a
scratch script. Managing packages or the lockfile (`npm install`, `npm ci`, `npm view`,
`npm ls`, `npm audit`) stays allowed: a change to the lockfile changes `_npm-deps`'s stamp
hash, so the next recipe reinstalls anyway.

THE WAY THROUGH. A segment is allowed when an earlier segment of the same `&&` chain is
`just ... _npm-deps`. The stamp check costs milliseconds when node_modules is current, so
`just _npm-deps && npx vitest run src/foo.test.ts` keeps a targeted run cheap. Any other
separator ends the chain -- after `;`, `||`, `|`, `&` or a newline the install may have
failed and the command still runs.

Like the other Bash guards this is a nudge, not a boundary: `bash -c "npx ..."`, a
subshell, a wrapper such as `xargs`, or a script outside the repo that requires the repo's
modules by path evades it, an unparseable tail is dropped by the
shared tokeniser, and any exception allows the command.

Standard library only; the sibling modules are loaded by path -- see check_bead_model.py's
module docstring for why.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from types import ModuleType


# Loading a sibling would otherwise leave a __pycache__ beside the delivered copies, an
# untracked directory in .fleet/ that nothing owns.
sys.dont_write_bytecode = True


def _load_sibling(name: str) -> ModuleType:
    path = Path(__file__).resolve().parent / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        message = f"cannot load {name} from {path}"
        raise RuntimeError(message)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_shell_tokenise = _load_sibling("_shell_tokenise")
_hook_log = _load_sibling("_hook_log")

_HOOK_NAME = "require_npm_deps.py"
_INSTALL_RECIPE = "_npm-deps"
_BLOCK_MARKER = "# BEGIN FLEET RECIPES (NPM)"
_JUSTFILE_NAMES = ("justfile", "Justfile", ".justfile")
_CHAIN = "&&"
_NODE_MODULES_BIN = "node_modules/.bin/"
_PROJECT_DIR_LINE = re.compile(r"""^npm_project_dir\s*:=\s*["']([^"']*)["']""", re.MULTILINE)
_UNKNOWN_NODE_MODULES = "the repo's node_modules"
_UNKNOWN_LOCKFILE = "its package-lock.json"

# npm subcommands that execute package code, with the aliases npm accepts for each.
_NPM_RUNNING_SUBCOMMANDS = frozenset(
    {"run", "run-script", "rum", "urn", "test", "tst", "t", "start", "stop", "restart", "exec", "x"}
)
# npm options whose value is the next token, so it is not mistaken for the subcommand.
_NPM_VALUE_OPTIONS = frozenset({"--prefix", "-C", "--workspace", "-w"})
_NPX_VALUE_OPTIONS = _NPM_VALUE_OPTIONS | {"--package", "-p", "--call", "-c"}
# npm and npx options naming the directory whose install they run from.
_PREFIX_OPTIONS = frozenset({"--prefix", "-C"})
# node options whose value is the next token, so it is not mistaken for a script path.
_NODE_VALUE_OPTIONS = frozenset({"-e", "--eval", "-p", "--print", "-r", "--require", "--import"})
_ENV_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def allow() -> None:
    _hook_log.log_decision(_HOOK_NAME, "PreToolUse", "Bash", "allow")
    sys.exit(0)


def deny(reason: str) -> None:
    _hook_log.log_decision(_HOOK_NAME, "PreToolUse", "Bash", "deny", reason)
    json.dump(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        },
        sys.stdout,
    )
    sys.exit(0)


class NpmRepo(NamedTuple):
    """The npm-family repo a command runs in, and the install the hook guards there."""

    is_npm: bool
    root: Path
    node_modules: str
    lockfile: str


_NOT_AN_NPM_REPO = NpmRepo(is_npm=False, root=Path(), node_modules="", lockfile="")


def find_npm_repo(start: Path) -> NpmRepo:
    """The repo whose nearest justfile at or above `start` holds the synced NPM_DEPS block.

    The install is named from the justfile's `npm_project_dir`, which the synced `_npm-deps`
    recipe requires; a justfile this cannot read it from gets generic names instead.
    """
    for directory in (start, *start.parents):
        for name in _JUSTFILE_NAMES:
            justfile = directory / name
            if justfile.is_file():
                text = justfile.read_text(encoding="utf-8")
                if _BLOCK_MARKER not in text:
                    return _NOT_AN_NPM_REPO
                root = directory.resolve()
                match = _PROJECT_DIR_LINE.search(text)
                if not match:
                    return NpmRepo(True, root, _UNKNOWN_NODE_MODULES, _UNKNOWN_LOCKFILE)
                project = PurePosixPath(match.group(1))
                return NpmRepo(True, root, str(project / "node_modules"), str(project / "package-lock.json"))
    return _NOT_AN_NPM_REPO


class Boundary(NamedTuple):
    """Where relative paths start, and the repo root that paths are judged inside or outside."""

    cwd: Path
    root: Path

    def contains(self, path_text: str) -> bool:
        """Whether `path_text`, read as the shell would from `cwd`, resolves inside the root."""
        return (self.cwd / Path(path_text).expanduser()).resolve().is_relative_to(self.root)


def first_operand(arguments: list[str], value_options: frozenset[str]) -> str:
    """The first argument that is not an option or an option's value; empty if there is none."""
    skip_next = False
    for argument in arguments:
        if skip_next:
            skip_next = False
            continue
        if argument.startswith("-"):
            skip_next = argument in value_options
            continue
        return argument
    return ""


def prefix_option(arguments: list[str], value_options: frozenset[str], *, stop_at_operand: bool) -> str:
    """The value of the last `--prefix` or `-C` before `--`; empty if there is none.

    npx reads its own options only before the package it runs, so for npx the scan also stops
    at the first operand: anything after it belongs to the program.
    """
    prefix = ""
    take_prefix = skip_next = False
    for argument in arguments:
        if take_prefix:
            prefix, take_prefix = argument, False
            continue
        if skip_next:
            skip_next = False
            continue
        if argument == "--":
            break
        name, has_value, value = argument.partition("=")
        if name in _PREFIX_OPTIONS:
            if has_value:
                prefix = value
            else:
                take_prefix = True
            continue
        if argument.startswith("-"):
            skip_next = not has_value and argument in value_options
            continue
        if stop_at_operand:
            break
    return prefix


def runs_package_code(segment: list[str], boundary: Boundary) -> bool:
    """Whether `segment` executes code out of the repo's own install."""
    words = segment
    while words and _ENV_ASSIGNMENT.match(words[0]):
        words = words[1:]
    if not words:
        return False
    program, arguments = words[0], words[1:]
    if _NODE_MODULES_BIN in program:
        return boundary.contains(program)
    if program == "npx":
        prefix = prefix_option(arguments, _NPX_VALUE_OPTIONS, stop_at_operand=True)
        return not prefix or boundary.contains(prefix)
    if program == "npm":
        if first_operand(arguments, _NPM_VALUE_OPTIONS) not in _NPM_RUNNING_SUBCOMMANDS:
            return False
        prefix = prefix_option(arguments, _NPM_VALUE_OPTIONS, stop_at_operand=False)
        return not prefix or boundary.contains(prefix)
    if program == "node":
        script = first_operand(arguments, _NODE_VALUE_OPTIONS)
        return script != "" and boundary.contains(script)
    return False


def installs(segment: list[str]) -> bool:
    """Whether `segment` is a `just` call that runs `_npm-deps`."""
    return bool(segment) and segment[0] == "just" and _INSTALL_RECIPE in segment[1:]


def unguarded_segment(tokens: list[str], boundary: Boundary) -> list[str]:
    """The first segment that runs package code outside an `_npm-deps` chain; empty if none."""
    segment: list[str] = []
    installed = False
    for token in [*tokens, ";"]:
        if token not in _shell_tokenise.COMMAND_SEPARATORS:
            segment.append(token)
            continue
        if not installed and runs_package_code(segment, boundary):
            return segment
        installed = (installed or installs(segment)) and token == _CHAIN
        segment = []
    return []


def denial(segment: list[str], repo: NpmRepo) -> str:
    command = " ".join(segment)
    return (
        f"Blocked: `{command}` runs package code from {repo.node_modules}, which may not match "
        f"{repo.lockfile} -- after a lockfile change it tests the old packages and gives a false "
        f"result. Run the repo's just recipe for this instead, or chain the install first: "
        f"`just {_INSTALL_RECIPE} && {command}` (it costs milliseconds when node_modules is current)."
    )


def main() -> None:
    # Standard-library-only script; malformed hook input raises, and the __main__ guard
    # below turns any exception into an allow.
    hook_input = json.load(sys.stdin)  # noqa: ML400
    cwd = Path(hook_input.get("cwd") or Path.cwd())
    repo = find_npm_repo(cwd)
    if not repo.is_npm:
        allow()
    command = (hook_input.get("tool_input") or {}).get("command", "")
    segment = unguarded_segment(_shell_tokenise.tokenise(command), Boundary(cwd, repo.root))
    if segment:
        deny(denial(segment, repo))
    allow()


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 - a hook bug must fail open, not block every Bash call
        allow()
