# backend/tests/test_access_check_diagram.py
"""
The access-check diagrams (docs/diagrams/sequence-access-check.md) against the code: each flow runs with
a call tracer on, and the diagram must name every call the code makes between the participants it shows,
no call the code doesn't make, and in the order the code makes them.

Verifies: AC-11 (docs/requirements/access-control.md)
"""

import asyncio
import importlib
import re
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from casbin import Enforcer, persist

from core.services.policies import PolicyManager
from core.services.policies.models import Policy
from core.utils.policy_tree import PolicyTree
from tests.policy_check import INSTANCE, USER, granted

DIAGRAMS = Path(__file__).resolve().parents[2] / "docs" / "diagrams"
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


def _diagram(name: str) -> tuple[set[str], list[set[tuple[str, str, str]]]]:
    """
    Return a checked diagram's participants, and the calls each of its messages names, in order, as
    (caller, callee, function).
    """
    blocks = _blocks((DIAGRAMS / "sequence-access-check.md").read_text())
    (block,) = [block for block in blocks if block.startswith(f"%% check: {name}\n")]
    calls = []
    for line in block.splitlines():
        found = MESSAGE.match(line)
        if found:
            source, target, words = found.groups()
            message = set()
            for function in re.findall(r"([A-Za-z_]\w*)\(", words):
                # A class named like a call ("PolicyTree(...)") is its constructor
                message.add((source, target, "__init__" if function[0].isupper() else function))
            if message:
                calls.append(message)
    return set(_names(block)), calls


class _Tracer:
    """Record each call between the diagrams' participants while a flow runs."""

    def __init__(self):
        self.calls: list[tuple[str, str, str]] = []

    def participant(self, frame) -> str | None:
        if frame is None:
            return None
        owner = frame.f_locals.get("self")
        if isinstance(owner, PolicyManager):
            return "PM"
        if isinstance(owner, Enforcer):
            return "CE"
        if isinstance(owner, persist.Adapter):
            return "DB"
        filename = frame.f_code.co_filename
        if filename.endswith("injectors.py"):
            return "INJ"
        if filename.endswith("policy_tree.py"):
            return "PT"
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
        self.calls.append((self.participant(frame.f_back) or "E", callee, name))

    def run(self, flow) -> list[tuple[str, str, str]]:
        self.calls = []
        sys.setprofile(self)
        try:
            flow()
        finally:
            sys.setprofile(None)
        return self.calls


def _assert_matches(name: str, runs: list[list[tuple[str, str, str]]]):
    shown, diagram = _diagram(name)
    runs = [[call for call in run if call[0] in shown and call[1] in shown] for run in runs]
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


def test_the_deciding_diagram_shows_the_calls_a_decision_makes_in_order(monkeypatch):
    policy_manager = granted(("read", "b/study/sub-01/*"), ("read", "b/study/sub-*/anat/*.nii"))
    tracer = _Tracer()

    def check(path: str):
        return lambda: policy_manager.validate_policy(
            Policy(user_uuid=USER, instance_uuid=INSTANCE, resource=path, action="read")
        )

    runs = [
        # The first check after a change: Alice's tree is built from her stored policies
        tracer.run(check("b/study/sub-07/anat/t1.nii")),
        # Her tree is kept: a held folder on the way up
        tracer.run(check("b/study/sub-01/func/run1.nii")),
        # A folder that only leads to a pattern's files
        tracer.run(check("b/study/sub-07/")),
        # Every file a folder operation touches, with one tree
        tracer.run(lambda: policy_manager.validate_resources(
            USER, INSTANCE, ["b/study/sub-01/a.nii", "b/study/sub-07/anat/t1.nii", "b/other/a.nii"], "read"
        )),
    ]
    # A name no well-formed path has: refused, with no policy read
    runs.append(tracer.run(check("b/study/sub-01/./run1.nii")))
    # The first check after another user's change
    policy_manager.add_policy(Policy(user_uuid=uuid4(), instance_uuid=INSTANCE, resource="b/other/*", action="read"))
    runs.append(tracer.run(check("b/study/sub-01/func/run1.nii")))
    # The file tree's endpoints themselves, with stand-ins for the database (as in test_file_tree_checks.py)
    file_tree = importlib.import_module("tests.test_file_tree_checks")

    async def no_children(session, bucket, folder_id):
        return False

    monkeypatch.setattr(file_tree.endpoint, "has_folder_children", no_children)
    instance = str(file_tree.INSTANCE)
    folder, child_folders, files = file_tree._folder(4), [file_tree._folder(5)], [file_tree._file(15)]
    everything = sorted(file_tree.FOLDERS, key=lambda number: file_tree.FOLDERS[number][0])
    policy_manager = file_tree.granted(*file_tree.GRANTS)
    runs += [
        # A folder's children, the first listing: the user's tree is built
        tracer.run(lambda: asyncio.run(file_tree.endpoint.dashboard_children_db(
            instance, "read", 4, file_tree.TOKEN, file_tree.Session(folder, child_folders, files), file_tree.USERS,
            policy_manager, file_tree.INSTANCES))),
        # The whole tree, from the tree kept
        tracer.run(lambda: asyncio.run(file_tree.endpoint.dashboard_db(
            instance, "read", file_tree.TOKEN,
            file_tree.Session([file_tree._folder(1)], [file_tree._folder(number) for number in everything],
                              [file_tree._file(number) for number in file_tree.FILES]),
            file_tree.USERS, policy_manager, file_tree.INSTANCES))),
    ]
    _assert_matches("access-check", runs)


def test_the_change_diagram_shows_the_calls_a_change_makes_in_order():
    policy_manager = granted(("read", "b/study/sub-01/*"))
    tracer = _Tracer()
    policy = Policy(user_uuid=USER, instance_uuid=INSTANCE, resource="b/study/sub-02/*", action="read")
    runs = [
        tracer.run(lambda: policy_manager.add_policy(policy)),
        tracer.run(lambda: policy_manager.remove_policy(policy)),
    ]
    _assert_matches("policy-change", runs)


def test_the_diagrams_name_only_methods_the_policy_manager_has():
    for page in DIAGRAMS.rglob("*.md"):
        for block in _blocks(page.read_text()):
            names = _names(block)
            for line in block.splitlines():
                found = MESSAGE.match(line)
                if found and names.get(found.group(2), found.group(2)) in ("PolicyManager", "PolicyMgr"):
                    for function in re.findall(r"([A-Za-z_]\w*)\(", found.group(3)):
                        # "PolicyManager()" is the constructor, not a method
                        if function[0].isupper():
                            continue
                        assert hasattr(PolicyManager, function), f"{page.name}: {function}"


@pytest.mark.xfail(strict=True, reason="the trees are kept by the policy manager, not by Casbin's enforcer: a change made on the enforcer itself isn't seen")
def test_the_lifecycle_diagram_shows_when_a_users_tree_is_built_kept_and_dropped(monkeypatch):
    blocks = _blocks((DIAGRAMS / "sequence-access-check.md").read_text())
    (block,) = [block for block in blocks if block.startswith("%% check: tree-lifecycle\n")]
    shown = set(re.findall(r"^\s*(\S+)\s*-->\s*(\S+)\s*:", block, re.M))
    enforcer_module = sys.modules[type(granted().enforcer).__module__]
    built = []

    class Counting(PolicyTree):
        def __init__(self, policies):
            built.append(1)
            super().__init__(policies)

    monkeypatch.setattr(enforcer_module, "PolicyTree", Counting)

    def state_before_a_check():
        """NoTree if the user's next check has to build their tree, Built if it uses the one kept."""
        before = len(built)
        policy_manager.validate_policy(Policy(user_uuid=USER, instance_uuid=INSTANCE, resource="b/f/x", action="read"))
        return "Built" if len(built) == before else "NoTree"

    # App starts: no tree
    policy_manager = granted(("read", "b/f/*"))
    seen = {("[*]", state_before_a_check())}
    # That first check built it; another uses the same one
    seen.add(("NoTree", state_before_a_check()))
    seen.add(("Built", state_before_a_check()))
    # A change or reload that leaves the user's policies as they were keeps it
    policy_manager.add_policy(Policy(user_uuid=uuid4(), instance_uuid=INSTANCE, resource="b/g/*", action="read"))
    assert state_before_a_check() == "Built"
    # A change to the user's policies: built again at their next check
    policy_manager.add_policy(Policy(user_uuid=USER, instance_uuid=INSTANCE, resource="b/g/*", action="read"))
    seen.add(("Built", state_before_a_check()))
    # A restart is a new manager: nothing kept
    seen.add(("Built", "[*]"))
    assert seen == shown


def test_the_example_tree_is_the_tree_its_policies_make_and_reads_as_the_page_says():
    blocks = _blocks((DIAGRAMS / "sequence-access-check.md").read_text())
    (block,) = [block for block in blocks if block.startswith("%% check: tree-shape\n")]
    labels = {node: label.strip('"') for node, label in re.findall(r"(\w+)\[([^\]]+)\]", block)}
    labels["root"] = ""
    shown = set()
    for parent, kind, child in re.findall(r"^\s*(\w+)(?:\(\([^)]*\)\)|\[[^\]]*\])?\s*-->\|\"?([^|\"]+)\"?\|\s*(\w+)", block, re.M):
        part, _, mark = labels[child].partition(" ")
        shown.add((labels[parent].split(" ")[0], kind, part, mark == "✔"))

    tree_module = importlib.import_module("core.utils.policy_tree")
    tree = tree_module.PolicyTree([("b/study/sub-01/**", "read"), ("b/study/sub-*/anat/*.nii", "read"),
                                   ("b/notes.txt", "read")])
    made = set()

    def walk(node, name):
        branches = [("name", part, child) for part, child in node.names.items()]
        branches += [("pattern", part, child) for part, child in node.patterns.items()]
        if node.any_depth is not None:
            branches.append(("**", "**", node.any_depth))
        for kind, part, child in branches:
            made.add((name, kind, part, child.ends or child.ends_as_text))
            walk(child, part)

    walk(tree.machine("read").root, "")
    assert made == shown

    def read(path):
        state = tree.start("read")
        for part in tree_module.parts_of(path):
            state = tree.step(state, part)
        return state

    assert len(read("b/study/").at) == 1 and len(read("b/study/sub-01/").at) >= 2
    assert read("b/study/sub-01/").whole and tree.decide("b/study/sub-01/anat/t1.nii", "read")
    assert not tree.allowed(read("b/other/")) and not tree.decide("b/other/x.nii", "read")
