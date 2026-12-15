"""
One user's policies on one storage instance as their policy tree, read one name of a path at a time:
deciding a path costs a step per name in it however many policies are stored, and a folder's children
are each decided by one step from the folder.

The policies are kept as a trie of their names. A name with no wildcard is a branch found by lookup;
any other part of a pattern ("*.nii", "sub-*") is a branch tried on each name; "**" is a branch that
takes any number of names. A state is the set of places in the trie that the names read so far reach.
For files, folders at any depth ("b/f/**") and what is directly in a folder ("b/f/*") a state holds a
few places and a step is a few lookups; other patterns can hold more places, each tried on the name.

One answer is read off a state: allowed (the path read so far is covered: a file granted, or a folder
granted or on the way to something granted). Nothing is covered below a folder that isn't. Below a
folder held whole ("b/f/**") everything is granted, so a step there looks at no policy, however many
are nested in it. Many paths are decided by stepping the folders they share once (traverse, behind
decide_all), and a listing steps each child from its folder's state (Lister).

A request with an empty, "." or ".." name is badly formed and refused: nothing covers it. A stored
policy the save check would refuse (such a name, or "**" inside a name) grants nothing.

Requirements: AC-1, AC-5, AC-11 (docs/requirements/access-control.md).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from functools import lru_cache
from itertools import accumulate
from typing import NamedTuple

from wcmatch import glob

from core.utils.policy_paths import ANY_DEPTH, is_pattern, is_safe_request_path

# The policy action allowing every action
EVERY_ACTION = "*"
# Names no well-formed path has: a request with one is refused, a policy with one grants nothing
UNFORMED = frozenset(["", ".", ".."])
# Characters that make a part of a pattern match something other than the name it spells
WILDCARDS = frozenset("*?[\\")
# After the last of these a pattern's part is plain text, which every name it matches ends with
PATTERN_CHARACTERS = "*?[]\\"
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
    a glob does inside a whole path ("*" any run of characters, hidden names included; case counts).
    """
    return glob.compile(part, flags=glob.CASE | glob.DOTGLOB).match


def ending_needed(part: str) -> str | None:
    """
    Return the ending (the text after a name's last ".") of every name one part of a pattern matches,
    or None if the part doesn't fix one: its text after the last pattern character, if that has a ".".

    Example: "*.nii" -> "nii"; "*.nii.gz" -> "gz"; "sub-*" -> None; "*.[nN]ii" -> None
    """
    tail = part[max(part.rfind(character) for character in PATTERN_CHARACTERS) + 1:]
    if "." not in tail:
        return None
    return tail.rsplit(".", 1)[1]


def ending_of(name: str) -> str | None:
    """
    Return the text after a name's last ".", or None.

    Example: "x.nii.gz" -> "gz"; "README" -> None
    """
    if "." not in name:
        return None
    return name.rsplit(".", 1)[1]


class Node:
    """A place in the trie: the names of some policies up to here, and the ways they go on."""

    __slots__ = ("names", "patterns", "tried", "any_depth", "after_any_depth", "ends", "ends_as_text")

    def __init__(self, after_any_depth: bool = False):
        # On by a name spelled out, by a pattern tried on the name, or by "**"
        self.names: dict[str, Node] = {}
        self.patterns: dict[str, Node] = {}
        # The patterns filed by the ending they need (None: any), each with its matcher: a name is
        # tried only against those its own ending allows
        self.tried: dict[str | None, list[tuple]] = {}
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
    # No name read so far is empty, "." or "..": otherwise nothing at or below is covered
    formed: bool
    up: State | None
    part: str
    # A folder held whole ("**" ends a policy here), or a path below one: everything below is granted
    whole: bool = False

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
        for path in paths:
            self._add(path)
        everything = self.root.any_depth is not None and self.root.any_depth.ends
        self.start = State(self, *_closure({self.root}, ()), None, True, None, "", everything)

    def _add(self, path: str) -> None:
        pattern = is_pattern(path)
        parts = path.split("/")
        if any(part in UNFORMED for part in parts) or (
            pattern and any(ANY_DEPTH in part and part != ANY_DEPTH for part in parts)
        ):
            # A policy the save check would refuse grants nothing
            return
        node = self.root
        for part in parts:
            if pattern and part == ANY_DEPTH:
                if node.any_depth is None:
                    node.any_depth = Node(after_any_depth=True)
                node = node.any_depth
            elif pattern and not WILDCARDS.isdisjoint(part):
                if part not in node.patterns:
                    node.patterns[part] = Node()
                    node.tried.setdefault(ending_needed(part), []).append(
                        (name_matcher(part), node.patterns[part])
                    )
                node = node.patterns[part]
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
        if state.whole:
            # Granted whatever the policies nested below say: none is looked at
            return State(self, NOWHERE, NOWHERE, folder, True, state, part, True)
        at, within = set(), set(state.within)
        ending = ending_of(name)
        for node in state.at:
            child = node.names.get(name)
            if child is not None:
                at.add(child)
            if node.tried:
                for matches, child in node.tried.get(None, ()):
                    if matches(name):
                        at.add(child)
                if ending is not None:
                    for matches, child in node.tried.get(ending, ()):
                        if matches(name):
                            at.add(child)
            if node.any_depth is not None:
                within.add(node.any_depth)
        reached, within = _closure(at, within)
        # A "**" that ends a policy has taken this name, or takes what is below this folder
        whole = any(node.ends for node in within) or (
            folder and any(node.any_depth is not None and node.any_depth.ends for node in reached)
        )
        return State(self, reached, within, folder, True, state, part, whole)

    def allowed(self, state: State) -> bool:
        """Return whether the path read so far is covered: granted, or a folder on the way to a grant."""
        if state.folder is None or not state.formed:
            return False
        if state.whole:
            return True
        return self._grants(state) or bool(state.folder and self._leads(state))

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
        # A policy goes on past the folder: the folder leads to it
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
        below a folder that isn't covered.

        Example: (["b/f/a.nii", "b/g/a.nii"], "read") with only "b/f/*" held -> [True, False]
        """
        answers = [False] * len(paths)
        for index in traverse(self.machine(action), request_trie(paths)):
            answers[index] = True
        return answers


def request_trie(paths: Iterable[str]) -> dict:
    """
    Return the paths as a trie of their parts, each part a key; the key None lists the indexes of the
    paths that end at a place.

    Example: ["b/f/x", "b/g/"] -> {"b/": {"f/": {"x": {None: [0]}}, "g/": {None: [1]}}}
    """
    top: dict = {}
    for index, path in enumerate(paths):
        place = top
        for part in parts_of(path):
            place = place.setdefault(part, {})
        place.setdefault(None, []).append(index)
    return top


def traverse(machine: Machine, requests: dict) -> Iterator[int]:
    """
    Yield the index of each path in a request trie that is covered, stepping each part once from the
    state of the folder above it and nothing below a folder that isn't covered.

    Example: traverse(machine, request_trie(["b/f/a.nii", "b/g/a.nii"])) yields 0 with only "b/f/*" held
    """
    waiting = [(machine.start, requests)]
    while waiting:
        state, place = waiting.pop()
        for part, below in place.items():
            if part is None:
                continue
            reached = machine.step(state, part)
            # Nothing is covered below a folder that isn't
            if not machine.allowed(reached):
                continue
            yield from below.get(None, ())
            if len(below) > (None in below):
                waiting.append((reached, below))


class Lister:
    """
    Answer which actions are allowed on path after path, keeping each folder's state per action: a path
    whose folder was decided before costs one step, as a listing's children do; any other is walked
    from the top once.

    Example: Lister(tree, ["read"]).allowed_actions("b/f/x.nii") -> ["read"] with "b/f/*" held for read
    """

    def __init__(self, tree: PolicyTree, actions: Iterable[str]):
        self._tree = tree
        self._actions = list(actions)
        # Per action, the states of the folders stepped so far, by path
        self._folders: dict[str, dict[str, State]] = {}

    def allowed_actions(self, resource: str, actions: Iterable[str] | None = None) -> list[str]:
        """Return the actions the user may take on the resource, from ``actions`` or the lister's own."""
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
