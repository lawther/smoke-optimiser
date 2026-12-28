#!/usr/bin/env -S uv run --script
# Fleet-managed copy of fleet payload/github/check_release_gated.py. Do not edit it here:
#      edit it there, then run `just sync` in fleet.
# /// script
# requires-python = ">=3.14"
# dependencies = [
#     "pydantic>=2.12",
#     "pyyaml>=6.0.3",
# ]
# ///
"""Fail if a workflow can ship code that has not passed the repo's gate.

Nothing stops a release PR being merged with its CI red, unapproved, or run before main moved on.
So the job that ships must itself be behind the gate, which is either of:

- `just precommit`, run on the code being shipped; or
- `just verify-release-tested <tag>`, which proves a successful CI run tested the tag's exact tree.

A job ships if it can reach users: it holds a secret other than GITHUB_TOKEN, may write packages
or mint an identity token, or runs a publishing command or action. release-please's own step does
not count, since what it opens is the release that the gate then judges.

A shipping job passes if a gate step comes before anything in it that ships, or if it needs, directly
or through other jobs, a job that has a gate step. A gate step under an `if:` or `continue-on-error`
does not count, and neither does needing the gate from a job whose `if:` runs it after a failure. A
job that calls a workflow in this repo is judged by that workflow, which may have other triggers.

This script judges the repo at the working directory, or at the repo root given as its only
argument.
"""

from __future__ import annotations

import argparse
import importlib
import json
import pathlib
import re
import sys

# Importing a sibling would otherwise leave a __pycache__ beside the delivered copies, an
# untracked directory in .fleet/ that nothing owns.
sys.dont_write_bytecode = True
_HERE = pathlib.Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
workflows = importlib.import_module("workflows")

_LOCAL_PREFIX = "./"
_RELEASE_PLEASE_ACTION = "googleapis/release-please-action@"
_PUBLISHING_ACTIONS = ("pypa/gh-action-pypi-publish@",)
_SHIPPING_PERMISSIONS = frozenset({"id-token", "packages"})
_WRITE = "write"
_WRITE_ALL = "write-all"
_INHERIT = "inherit"

_SECRET = re.compile(r"\bsecrets\s*(?:\.\s*(?!GITHUB_TOKEN\b)\w|\[)")
# A gate followed by `||`, `;` or a pipe can fail without failing the step.
_GATE = re.compile(
    r"^\s*just\s+(?:(?:-\S+|\w+=\S+)\s+)*(?:precommit|verify-release-tested(?:\s+[^\s;|&]+)?)\s*(?:#.*)?$", re.MULTILINE
)
_PUBLISHING_COMMAND = re.compile(
    r"--draft=false\b"
    r"|\bgh\s+release\s+create\b(?![^\n]*--draft\b)"
    r"|\b(?:npm|pnpm|yarn|cargo|uv|poetry)\s+publish\b"
    r"|\btwine\s+upload\b"
    r"|\bwrangler(?:@\S+)?\s+(?:pages\s+)?deploy\b"
    r"|\bdocker\s+push\b"
)
_RUNS_AFTER_FAILURE = re.compile(r"\b(?:always|failure|cancelled)\s*\(")


def _holds_secret(value: object) -> bool:
    return _SECRET.search(json.dumps(value, default=str)) is not None


def _is_gate(step: workflows.Step) -> bool:
    return not step.condition and not step.continue_on_error and _GATE.search(step.run) is not None


def _step_ships(step: workflows.Step) -> bool:
    if step.run:
        return _holds_secret([step.run, step.env]) or _PUBLISHING_COMMAND.search(step.run) is not None
    return step.uses.startswith(_PUBLISHING_ACTIONS)


def _can_write(permissions: dict[str, str] | str) -> bool:
    if isinstance(permissions, str):
        return permissions == _WRITE_ALL
    return any(permissions.get(scope) == _WRITE for scope in _SHIPPING_PERMISSIONS)


def _job_ships(job: workflows.Job, workflow: workflows.Workflow) -> bool:
    if job.uses.startswith(_LOCAL_PREFIX):
        return False
    handed_to_actions = [
        [step.env, step.inputs] for step in job.steps if step.uses and not step.uses.startswith(_RELEASE_PLEASE_ACTION)
    ]
    return (
        any(_step_ships(step) for step in job.steps)
        or _can_write(job.permissions if job.sets_permissions else workflow.permissions)
        or job.secrets == _INHERIT
        or _holds_secret([job.secrets, job.env, workflow.env, handed_to_actions])
    )


def _gates_itself(job: workflows.Job) -> bool:
    """True if a gate step comes before every step that ships."""
    for step in job.steps:
        if _is_gate(step):
            return True
        if _step_ships(step):
            return False
    return False


def _is_gating_job(job: workflows.Job, gating_workflows: set[str]) -> bool:
    """True if the job cannot succeed unless the gate has."""
    if job.continue_on_error:
        return False
    return any(_is_gate(step) for step in job.steps) or job.uses in gating_workflows


def _behind_gate(jobs: dict[str, workflows.Job], gating_workflows: set[str]) -> set[str]:
    """The jobs that cannot start until a gate has passed."""
    gating = {name for name, job in jobs.items() if _is_gating_job(job, gating_workflows)}
    behind: set[str] = set()
    grew = True
    while grew:
        reached = {
            name
            for name, job in jobs.items()
            if name not in behind
            and (gating | behind) & set(job.needs)
            and not _RUNS_AFTER_FAILURE.search(str(job.condition))
        }
        behind |= reached
        grew = bool(reached)
    return behind


def problems(parsed_workflows: list[workflows.Parsed]) -> list[workflows.Problem]:
    """Each job, across the repo's workflows, that can ship without the gate."""
    gating_workflows = {
        f"{_LOCAL_PREFIX}{parsed.path}"
        for parsed in parsed_workflows
        if any(_is_gating_job(job, set()) for job in parsed.workflow.jobs.values())
    }
    found = []
    for path, workflow, _text in parsed_workflows:
        behind = _behind_gate(workflow.jobs, gating_workflows)
        found += [
            workflows.Problem(
                path,
                f"job {name!r} can ship code the gate has not passed; before it ships, run `just precommit` or"
                " `just verify-release-tested <tag>` in it, or make it need a job that does",
            )
            for name, job in workflow.jobs.items()
            if _job_ships(job, workflow) and name not in behind and not _gates_itself(job)
        ]
    return found


def run(root: pathlib.Path) -> int:
    """Judge the repo at `root`, print what is wrong with it, and return the exit status."""
    try:
        read = workflows.read(root)
    except workflows.GitError as error:
        print(f"FAIL  {root}: {error}")
        return 1
    found = [*read.problems, *problems(read.workflows)]
    for problem in found:
        print(f"FAIL  {problem.path}: {problem.message}")
    if found:
        return 1
    print("ok    every job that ships is behind the gate")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", nargs="?", type=pathlib.Path, default=pathlib.Path(), help="repo root (default: .)")
    return run(parser.parse_args().root)


if __name__ == "__main__":
    sys.exit(main())
