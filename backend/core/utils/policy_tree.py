"""
One user's policies on one storage instance as their policy tree, read one name of a path at a time:
deciding a path costs a step per name in it however many policies are stored, and a folder's children
are each decided by one step from the folder.

The policies are kept as a trie of their names. A name with no wildcard is a branch found by lookup;
any other part of a pattern ("*.nii", "sub-*") is a branch tried on each name; "**" is a branch that
takes any number of names. A state is the set of places in the trie that the names read so far reach.
For files, folders at any depth ("b/f/**") and what is directly in a folder ("b/f/*") a state holds a
few places and a step is a few lookups; other patterns can hold more places, each tried on the name.

Three answers are read off a state: allowed (the path read so far is covered: a file granted, or a
folder granted or on the way to something granted), full (every path below is granted) and dead
(nothing at or below is). Many paths are decided by stepping the folders they share once
(decide_all), and a listing steps each child from its folder's state (Walker).

The tree answers as covers() (core/utils/policy_paths.py) does over each policy: covers() is the
definition and the tests compare the two. A path with an empty, "." or ".." name, and a policy the
save check would refuse, are decided by covers() itself, on the whole path.

Requirements: AC-1, AC-5, AC-11 (docs/requirements/access-control.md).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache
from itertools import accumulate
from typing import NamedTuple

from wcmatch import glob

from core.utils import policy_paths
from core.utils.policy_paths import ANY_DEPTH, is_pattern, is_safe_request_path

# The policy action allowing every action
EVERY_ACTION = "*"
# Names no well-formed path has: a path with one is decided by covers() on the whole path
UNFORMED = frozenset(["", ".", ".."])
# Characters that make a part of a pattern match something other than the name it spells
WILDCARDS = frozenset("*?[\\")
# A path's parts as they are stepped: each folder's name with its "/", then a file's name
PARTS = re.compile(r"[^/]*/|[^/]+$")
NOWHERE: frozenset = frozenset()


def parts_of(path: str) -> list[str]:
    """
    Return the parts a path is stepped by from the top: each folder's name with its "/", then a file's.

    Example: "b/f/x.nii" -> ["b/", "f/", "x.nii"]; "b/f/" -> ["b/", "f/"]; "b//x" -> ["b/", "/", "x"]
    """
    return PARTS.findall(path)


@lru_cache(maxsize=None)
def name_matcher(part: str):
    """
    Return the matcher for one part of a pattern, compiled once per process: it matches one name as
    covers() does inside a whole path ("*" any run of characters, hidden names included; case counts).
    """
    return glob.compile(part, flags=glob.CASE | glob.DOTGLOB).match


class Node:
    """A place in the trie: the names of some policies up to here, and the ways they go on."""

    __slots__ = ("names", "patterns", "any_depth", "after_any_depth", "ends", "ends_as_text")

    def __init__(self, after_any_depth: bool = False):
        # On by a name spelled out, by a pattern tried on the name, or by "**"
        self.names: dict[str, Node] = {}
        self.patterns: dict[str, Node] = {}
        self.any_depth: Node | None = None
        # Reached through "**": a pattern ending here needs the "**" to have taken a name
        self.after_any_depth = after_any_depth
        # A pattern ends here (it matches a file or a folder), or a path compared as text (a file)
        self.ends = False
        self.ends_as_text = False

    def goes_on(self) -> bool:
        return bool(self.names or self.patterns or self.any_depth)


class State(NamedTuple):
    """Where the parts read so far lead, for one action."""

    machine: Machine
    # The places reached, and the places after a "**" that has taken a name (it can take more)
    at: frozenset
    within: frozenset
    # Whether the last part read was a folder's; None before any
    folder: bool | None
    # No name read so far is empty, "." or "..": otherwise covers() decides, on the whole path
    formed: bool
    up: State | None
    part: str

    @property
    def path(self) -> str:
        """The path read so far, joined from the parts."""
        parts, state = [], self
        while state is not None:
            parts.append(state.part)
            state = state.up
        return "".join(reversed(parts))


class Machine:
    """The trie of one action's policies: those for the action and those for every action."""

    def __init__(self, paths: Iterable[str]):
        self.root = Node()
        self.paths = list(paths)
        # Policies the save check would refuse: decided by covers() on the whole path
        self.others: list[str] = []
        for path in self.paths:
            self._add(path)
        self.start = State(self, *_closure({self.root}, ()), None, True, None, "")

    def _add(self, path: str) -> None:
        pattern = is_pattern(path)
        parts = path.split("/")
        if any(part in UNFORMED for part in parts) or (
            pattern and any(ANY_DEPTH in part and part != ANY_DEPTH for part in parts)
        ):
            self.others.append(path)
            return
        node = self.root
        for part in parts:
            if pattern and part == ANY_DEPTH:
                if node.any_depth is None:
                    node.any_depth = Node(after_any_depth=True)
                node = node.any_depth
            elif pattern and not WILDCARDS.isdisjoint(part):
                node = node.patterns.setdefault(part, Node())
            else:
                node = node.names.setdefault(part, Node())
        if pattern:
            node.ends = True
        else:
            node.ends_as_text = True

    def step(self, state: State, part: str) -> State:
        """
        Return the state after one more part: a folder's name with its "/", or a file's name.

        Example: step(start, "b/") then step(that, "x.nii") reads "b/x.nii"
        """
        if state.folder is False:
            raise ValueError(f"Nothing is below the file {state.path!r}")
        folder = part.endswith("/")
        name = part[:-1] if folder else part
        if "/" in name or not part:
            raise ValueError(f"{part!r} is not one name")
        if not state.formed or name in UNFORMED:
            return State(self, NOWHERE, NOWHERE, folder, False, state, part)
        at, within = set(), set(state.within)
        for node in state.at:
            child = node.names.get(name)
            if child is not None:
                at.add(child)
            for pattern, child in node.patterns.items():
                if name_matcher(pattern)(name):
                    at.add(child)
            if node.any_depth is not None:
                within.add(node.any_depth)
        return State(self, *_closure(at, within), folder, True, state, part)

    def allowed(self, state: State) -> bool:
        """Return whether the path read so far is covered, as covers() says over each policy."""
        if state.folder is None:
            return False
        if state.formed:
            if self._grants(state) or (state.folder and self._leads(state)):
                return True
            if not self.others:
                return False
            policies = self.others
        else:
            policies = self.paths
        path = state.path
        return any(policy_paths.covers(path, policy) for policy in policies)

    def full(self, state: State) -> bool:
        """
        Return whether every well-formed path below is granted: the state holds a "**" that ends a
        policy. False is always safe to answer.
        """
        if not state.formed or state.folder is False:
            return False
        return any(node.ends for node in state.within) or any(
            node.any_depth is not None and node.any_depth.ends for node in state.at
        )

    def dead(self, state: State) -> bool:
        """Return whether nothing at or below the path read so far is covered."""
        if state.folder is None:
            return not (self.root.goes_on() or self.others)
        # A folder is covered exactly when it is granted or on the way to something granted
        return not self.allowed(state)

    def _grants(self, state: State) -> bool:
        if not state.folder and any(node.ends_as_text for node in state.at):
            return True
        if any(node.ends and not node.after_any_depth for node in state.at):
            return True
        if any(node.ends for node in state.within):
            return True
        # A folder's "/" ends its path with an empty name, which only "**" takes: "b/**" grants "b/"
        return bool(state.folder) and any(
            node.any_depth is not None and node.any_depth.ends for node in state.at
        )

    @staticmethod
    def _leads(state: State) -> bool:
        # A policy goes on past the folder: what covers() calls leading to it
        return any(node.goes_on() for node in state.at)


def _closure(at: Iterable[Node], within: Iterable[Node]) -> tuple[frozenset, frozenset]:
    """
    Return the places reached without taking a name, with the places inside a "**": leaving a "**"
    that has taken a name, or passing one that takes none.
    """
    within = frozenset(within)
    reached = set(at) | within
    waiting = list(reached)
    while waiting:
        node = waiting.pop()
        if node.any_depth is not None and node.any_depth not in reached:
            reached.add(node.any_depth)
            waiting.append(node.any_depth)
    return frozenset(reached), within


class PolicyTree:
    """
    Decide for the policies of one user on one storage instance, given as (path, action) pairs.

    Example: PolicyTree([("b/f/*", "read")]).decide("b/f/x.nii", "read") -> True
    """

    def __init__(self, policies: Iterable[tuple[str, str]]):
        self._policies = list(policies)
        # Built at the first decision for each action
        self._machines: dict[str, Machine] = {}

    def machine(self, action: str) -> Machine:
        """Return the trie of the policies for ``action`` and for every action."""
        machine = self._machines.get(action)
        if machine is None:
            held = _actions(action)
            machine = Machine(path for path, policy_action in self._policies if policy_action in held)
            self._machines[action] = machine
        return machine

    def start(self, action: str) -> State:
        """Return the state before any part is read."""
        return self.machine(action).start

    @staticmethod
    def step(state: State, part: str) -> State:
        """Return the state after one more part ("b/", "f/", then "x.nii")."""
        return state.machine.step(state, part)

    @staticmethod
    def allowed(state: State) -> bool:
        """Return whether the path read so far is covered."""
        return state.machine.allowed(state)

    @staticmethod
    def full(state: State) -> bool:
        """Return whether every well-formed path below is granted."""
        return state.machine.full(state)

    @staticmethod
    def dead(state: State) -> bool:
        """Return whether nothing at or below is covered."""
        return state.machine.dead(state)

    def decide(self, path: str, action: str) -> bool:
        """
        Return whether a policy for ``action``, or for every action, covers the path.

        Example: ("b/", "read") with only "b/f/*" held for read -> True: the folder leads to it
        """
        machine = self.machine(action)
        state = machine.start
        for part in parts_of(path):
            state = machine.step(state, part)
        return machine.allowed(state)

    def decide_all(self, paths: list[str], action: str) -> list[bool]:
        """
        Return decide()'s answer for each path, stepping each folder the paths share once and nothing
        below a folder that is dead.

        Example: (["b/f/a.nii", "b/g/a.nii"], "read") with only "b/f/*" held -> [True, False]
        """
        machine = self.machine(action)
        answers = [False] * len(paths)
        # The paths as a trie of their parts; None lists the paths that end at a place
        top: dict = {}
        for index, path in enumerate(paths):
            place = top
            for part in parts_of(path):
                place = place.setdefault(part, {})
            place.setdefault(None, []).append(index)
        waiting = [(machine.start, top)]
        while waiting:
            state, place = waiting.pop()
            for part, below in place.items():
                if part is None:
                    continue
                reached = machine.step(state, part)
                covered = machine.allowed(reached)
                if covered:
                    for index in below.get(None, ()):
                        answers[index] = True
                # A folder that isn't covered is dead: nothing below it is
                if covered and len(below) > (None in below):
                    waiting.append((reached, below))
        return answers


class Walker:
    """
    Answer get_allowed_actions() for path after path, keeping each folder's state per action: a path
    whose folder was decided before costs one step, as a listing's children do; any other is walked
    from the top once.

    Example: Walker(tree, ["read"]).allowed_actions("b/f/x.nii") -> ["read"] with "b/f/*" held for read
    """

    def __init__(self, tree: PolicyTree, actions: Iterable[str]):
        self._tree = tree
        self._actions = list(actions)
        # Per action, the states of the folders stepped so far, by path
        self._folders: dict[str, dict[str, State]] = {}

    def allowed_actions(self, resource: str, actions: Iterable[str] | None = None) -> list[str]:
        """Return the actions the user may take on the resource, from ``actions`` or the walker's own."""
        if not is_safe_request_path(resource):
            return []
        allowed: list[str] = []
        for action in self._actions if actions is None else actions:
            if action not in allowed and self._tree.allowed(self._state(resource, action)):
                allowed.append(action)
        return allowed

    def _state(self, path: str, action: str) -> State:
        folders = self._folders.get(action)
        if folders is None:
            folders = self._folders[action] = {"": self._tree.start(action)}
        parts = parts_of(path)
        ends = list(accumulate(len(part) for part in parts))
        # The nearest folder above already stepped: the parent, for a listing
        known = len(parts)
        while known and path[: ends[known - 1]] not in folders:
            known -= 1
        state = folders[path[: ends[known - 1]]] if known else folders[""]
        for index in range(known, len(parts)):
            state = self._tree.step(state, parts[index])
            if state.folder:
                folders[path[: ends[index]]] = state
        return state


def _actions(action: str) -> tuple[str, ...]:
    """
    Return the policy actions that allow an action: its own, and "*" for every action.

    Example: "read" -> ("read", "*"); "*" -> ("*",)
    """
    if action == EVERY_ACTION:
        return (EVERY_ACTION,)
    return (action, EVERY_ACTION)
