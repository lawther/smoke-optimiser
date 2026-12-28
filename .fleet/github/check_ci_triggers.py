#!/usr/bin/env -S uv run --script
# Fleet-managed copy of fleet payload/github/check_ci_triggers.py. Do not edit it here:
#      edit it there, then run `just sync` in fleet.
# /// script
# requires-python = ">=3.14"
# dependencies = [
#     "pydantic>=2.12",
#     "pyyaml>=6.0.3",
# ]
# ///
"""Fail if this repo's workflows start CI at times its visibility does not allow.

A private repo pays for every Actions minute, so its CI runs only when asked: on the release PR,
whose run GitHub holds until "Approve workflows to run" is clicked, or by a manual run. A public
repo's Actions are free, so its CI runs on every pull request and push to main. The repo's
fleet.toml `[github] visibility` says which it is, private unless declared public; the GitHub
settings sync in fleet checks that against GitHub.

In a private repo:

- No workflow runs on push, except release-please's own, which opens the release PR, and one that
  runs only on a tag push, which a release makes.
- A workflow that runs on pull_request runs on workflow_dispatch too, so any branch can be checked
  by hand. Its gate job fails any pull request whose head branch is not `release-please--*`, so
  such a PR shows red rather than a skip that reads as a pass, and every other job needs the gate.
  GitHub starts a pull request run from a branch pushed by hand without waiting for approval; the
  gate is what keeps that run to seconds. enphase_curtailer's ci.yml is the pattern.

In a public repo, some workflow runs on both pull_request and push to main.

The workflows are read as YAML and judged by shape, so a gate is recognised by its step: one whose
`if:` reads `github.head_ref` and `release-please--`, and whose `run:` ends in `exit 1`.

This script judges the repo at the working directory, or at the repo root given as its only
argument.
"""

from __future__ import annotations

import argparse
import enum
import importlib
import pathlib
import sys

# Importing a sibling would otherwise leave a __pycache__ beside the delivered copies, an
# untracked directory in .fleet/ that nothing owns.
sys.dont_write_bytecode = True
_HERE = pathlib.Path(__file__).resolve().parent
_CORE = _HERE.parent / "core"
for _directory in (_HERE, _CORE):
    if str(_directory) not in sys.path:
        sys.path.insert(0, str(_directory))
actions_refs = importlib.import_module("actions_refs")
fleet_config = importlib.import_module("fleet_config")
workflows = importlib.import_module("workflows")

MAIN = "main"
RELEASE_BRANCH_PREFIX = "release-please--"
_RELEASE_PLEASE_ACTION = "googleapis/release-please-action"
_HEAD_REF = "github.head_ref"
_FAIL_COMMAND = "exit 1"
_PATTERN = "see enphase_curtailer's .github/workflows/ci.yml"


class Event(enum.StrEnum):
    """A workflow trigger this check judges. The value is GitHub's name for it."""

    PUSH = "push"
    PULL_REQUEST = "pull_request"
    WORKFLOW_DISPATCH = "workflow_dispatch"


def _fails_other_pull_requests(step: workflows.Step) -> bool:
    condition = str(step.condition)
    return _HEAD_REF in condition and RELEASE_BRANCH_PREFIX in condition and step.run.strip().endswith(_FAIL_COMMAND)


def _is_gate(job: workflows.Job) -> bool:
    return not job.needs and any(_fails_other_pull_requests(step) for step in job.steps)


def _is_release_please(text: str) -> bool:
    return any(use.repository == _RELEASE_PLEASE_ACTION for use in actions_refs.uses(text))


def _gated(jobs: dict[str, workflows.Job], gates: set[str]) -> set[str]:
    """The jobs that cannot start until a gate has passed, the gates among them."""
    gated = set(gates)
    grew = True
    while grew:
        reached = {name for name, job in jobs.items() if name not in gated and gated & set(job.needs)}
        gated |= reached
        grew = bool(reached)
    return gated


def private_problems(parsed: workflows.Parsed) -> list[workflows.Problem]:
    """What, in one workflow of a private repo, would start CI unasked."""
    path, workflow = parsed.path, parsed.workflow
    found = []
    push = workflow.triggers.get(Event.PUSH)
    if push is not None and not push.tags_only and not _is_release_please(parsed.text):
        found.append(workflows.Problem(path, "runs on push; in a private repo only release-please and tag pushes may"))
    if Event.PULL_REQUEST not in workflow.triggers:
        return found
    if Event.WORKFLOW_DISPATCH not in workflow.triggers:
        found.append(
            workflows.Problem(path, "runs on pull_request but not workflow_dispatch, so no other branch can be run")
        )
    gates = {name for name, job in workflow.jobs.items() if _is_gate(job)}
    if not gates:
        found.append(
            workflows.Problem(
                path,
                f"runs on pull_request with no gate job failing PRs not from {RELEASE_BRANCH_PREFIX}*; {_PATTERN}",
            )
        )
        return found
    found += [
        workflows.Problem(path, f"job {name!r} does not need the gate job, so it runs unapproved on any pull request")
        for name in sorted(set(workflow.jobs) - _gated(workflow.jobs, gates))
    ]
    return found


def runs_on_every_change(workflow: workflows.Workflow) -> bool:
    """True if `workflow` runs on every pull request to main and every push to it."""
    push = workflow.triggers.get(Event.PUSH)
    pull_request = workflow.triggers.get(Event.PULL_REQUEST)
    return push is not None and pull_request is not None and push.includes(MAIN) and pull_request.includes(MAIN)


def problems(visibility: object, parsed_workflows: list[workflows.Parsed]) -> list[workflows.Problem]:
    """What, across the repo's workflows, breaks the rule for `visibility`."""
    if visibility is fleet_config.Visibility.PRIVATE:
        return [problem for parsed in parsed_workflows for problem in private_problems(parsed)]
    if parsed_workflows and not any(runs_on_every_change(parsed.workflow) for parsed in parsed_workflows):
        return [
            workflows.Problem(
                actions_refs.WORKFLOWS_DIR,
                f"no workflow runs on both pull_request and push to {MAIN}; a public repo's CI runs automatically",
            )
        ]
    return []


def run(root: pathlib.Path) -> int:
    """Judge the repo at `root`, print what is wrong with it, and return the exit status."""
    try:
        visibility = fleet_config.load(root).github.visibility
    except fleet_config.FleetConfigError as error:
        print(f"FAIL  {fleet_config.FLEET_TOML}: {'; '.join(error.problems)}")
        return 1
    try:
        read = workflows.read(root)
    except workflows.GitError as error:
        print(f"FAIL  {root}: {error}")
        return 1
    found = [*read.problems, *problems(visibility, read.workflows)]
    for problem in found:
        print(f"FAIL  {problem.path}: {problem.message}")
    if found:
        print(f"      [github] visibility in fleet.toml is {visibility.value}")
        return 1
    print(f"ok    every workflow starts CI as a {visibility.value} repo's should")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", nargs="?", type=pathlib.Path, default=pathlib.Path(), help="repo root (default: .)")
    return run(parser.parse_args().root)


if __name__ == "__main__":
    sys.exit(main())
