# backend/tests/test_access_check_diagram.py
"""
The access-check diagrams (docs/diagrams/sequence-access-check.md) against the code: each flow runs with
a call tracer on, and the diagram must name every call the code makes between its participants, no call
the code doesn't make, and in the order the code makes them. The other diagrams mustn't show Casbin
deciding, since nothing calls its matcher any more.

Verifies: AC-11 (docs/requirements/access-control.md)
"""

import re
import sys
from pathlib import Path

import pytest

from core.services.policies import PolicyManager
from core.services.policies.models import Policy
from tests.policy_check import INSTANCE, USER, granted

DIAGRAMS = Path(__file__).resolve().parents[2] / "docs" / "diagrams"
BACKEND = Path(__file__).resolve().parents[1]
MESSAGE = re.compile(r"^\s*(\w+)\s*-{1,2}>>\s*(\w+)\s*:(.*)$")

if not DIAGRAMS.is_dir():
    pytest.skip("the diagrams are checked from a full checkout, with docs/ beside backend/", allow_module_level=True)


def _blocks(text: str) -> list[str]:
    return re.findall(r"```mermaid\n(.*?)```", text, re.S)


def _names(block: str) -> dict[str, str]:
    """Return each participant's name in a diagram, by the alias its messages use."""
    names = {}
    for alias, _, name in re.findall(r"^\s*(?:participant|actor)\s+(\w+)(\s+as\s+(.+))?$", block, re.M):
        names[alias] = (name or alias).strip()
    return names


def _diagram(name: str) -> list[set[tuple[str, str, str]]]:
    """Return the calls each message of a checked diagram names, in order, as (caller, callee, function)."""
    blocks = _blocks((DIAGRAMS / "sequence-access-check.md").read_text())
    (block,) = [block for block in blocks if block.startswith(f"%% check: {name}\n")]
    calls = []
    for line in block.splitlines():
        found = MESSAGE.match(line)
        if found:
            source, target, words = found.groups()
            message = set()
            for function in re.findall(r"([A-Za-z_]\w*)\(", words):
                message.add((source, target, "__init__" if function == "PolicyIndex" else function))
            if message:
                calls.append(message)
    return calls


class _Tracer:
    """Record each call between the diagrams' participants while a flow runs."""

    def __init__(self, policy_manager):
        self.manager = policy_manager
        self.calls: list[tuple[str, str, str]] = []

    def participant(self, frame) -> str | None:
        if frame is None:
            return None
        owner = frame.f_locals.get("self")
        if owner is not None and owner is self.manager:
            return "PM"
        if owner is not None and owner is self.manager.enforcer:
            return "CE"
        if owner is not None and owner is self.manager.enforcer.adapter:
            return "DB"
        filename = frame.f_code.co_filename
        if filename.endswith("policy_index.py"):
            return "PI"
        if filename.endswith("policy_paths.py"):
            return "PP"
        return None

    def __call__(self, frame, event, arg):
        if event != "call":
            return
        callee = self.participant(frame)
        if callee is None:
            return
        name = frame.f_code.co_name
        # The enforcer's counted methods run through one wrapper; record the method it wraps
        if name == "counted":
            name = frame.f_locals["method"].__name__
        self.calls.append((self.participant(frame.f_back) or "E", callee, name))

    def run(self, flow) -> list[tuple[str, str, str]]:
        self.calls = []
        sys.setprofile(self)
        try:
            flow()
        finally:
            sys.setprofile(None)
        return self.calls


def _assert_matches(diagram: list[set[tuple[str, str, str]]], runs: list[list[tuple[str, str, str]]]):
    named = set().union(*diagram)
    made = {call for run in runs for call in run}
    between = {call for run in runs for call in run if call[0] != call[1]}
    assert named - made == set(), "the diagram names calls the code doesn't make"
    assert between - named == set(), "the code makes calls between participants that the diagram leaves out"
    # Order by each call's first time in a run: a loop (one policy after another) repeats its steps
    for run in runs:
        position = 0
        seen = set()
        for call in run:
            if call not in named or call in seen:
                continue
            seen.add(call)
            later = [at for at, shown in enumerate(diagram) if call in shown and at >= position]
            assert later, f"{call} is made after a step the diagram shows after it"
            position = later[0]


def test_the_deciding_diagram_shows_the_calls_a_decision_makes_in_order():
    policy_manager = granted(("read", "b/study/sub-01/*"), ("read", "b/study/sub-*/anat/*.nii"))
    tracer = _Tracer(policy_manager)

    def check(path: str):
        return lambda: policy_manager.validate_policy(
            Policy(user_uuid=USER, instance_uuid=INSTANCE, resource=path, action="read")
        )

    runs = [
        # The first check after a change: the policies are grouped and Alice's index is built
        tracer.run(check("b/study/sub-07/anat/t1.nii")),
        # Her index is kept: a held folder on the way up
        tracer.run(check("b/study/sub-01/func/run1.nii")),
        # A folder that only leads to a pattern's files, asked by the file tree
        tracer.run(lambda: policy_manager.get_allowed_actions(USER, INSTANCE, "b/study/sub-07/", ["read"])),
    ]
    _assert_matches(_diagram("access-check"), runs)


def test_the_change_diagram_shows_the_calls_a_change_makes_in_order():
    policy_manager = granted(("read", "b/study/sub-01/*"))
    tracer = _Tracer(policy_manager)
    policy = Policy(user_uuid=USER, instance_uuid=INSTANCE, resource="b/study/sub-02/*", action="read")
    runs = [
        tracer.run(lambda: policy_manager.add_policy(policy)),
        tracer.run(lambda: policy_manager.remove_policy(policy)),
    ]
    _assert_matches(_diagram("policy-change"), runs)


def test_no_diagram_shows_casbin_deciding_and_no_code_asks_it_to():
    for page in DIAGRAMS.rglob("*.md"):
        text = page.read_text()
        assert not re.search(r"->>\s*Casbin\s*:\s*(enforce|check)", text, re.I), page.name
        assert "Casbin authorizes" not in text, page.name
    for source in BACKEND.rglob("*.py"):
        if {"tests", ".venv", "site-packages"} & set(source.parts):
            continue
        assert ".enforce(" not in source.read_text(), source


def test_the_diagrams_name_only_methods_the_policy_manager_has():
    for page in DIAGRAMS.rglob("*.md"):
        for block in _blocks(page.read_text()):
            names = _names(block)
            for line in block.splitlines():
                found = MESSAGE.match(line)
                if found and names.get(found.group(2), found.group(2)) in ("PolicyManager", "PolicyMgr"):
                    for function in re.findall(r"([A-Za-z_]\w*)\(", found.group(3)):
                        assert hasattr(PolicyManager, function), f"{page.name}: {function}"
