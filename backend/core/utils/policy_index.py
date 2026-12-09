"""
One user's policies on one storage instance, as a map of nodes by path, so a decision costs one lookup
per folder in the requested path however many policies are stored.

reach() walks the requested path from the root once and says, for each action, whether the user may
act on ALL of what the path names (a file, or a folder and everything in it), on the folder ITSELF only
(a folder held on its own, "b/f/"), on SOME of it (a folder that leads to something held), or on NONE.
grants() is ALL or ITSELF and covers() anything but NONE: what policy_paths.grants() and covers() say
over each of the user's policies in turn. A pattern is still decided by policy_paths; the map only picks the
patterns that could apply.

Design: DS-policy-index. Requirements: AC-1, AC-5, AC-11 (docs/requirements/access-control.md).
"""

from __future__ import annotations

from collections.abc import Iterable, Set
from enum import Enum

from core.utils import policy_paths
from core.utils.policy_paths import ALL, is_pattern

# Characters that can make a part of a pattern match something other than itself. A "\" is counted too:
# a pattern's head stopping early only costs a little speed, one running on too far would deny.
WILDCARDS = "*?[\\"

# What a walk finds on the folder itself or on some of it when it finds nothing there (always, for a file)
NOTHING: frozenset[str] = frozenset()


def folders_of(path: str) -> list[str]:
    """
    Return the folders a path is in, outermost first, ending with the path itself if it's a folder.

    Example: "b/f/x.nii" -> ["b/", "b/f/"]; "b/f/" -> ["b/", "b/f/"]; "*" -> []
    """
    found = []
    end = path.find("/")
    while end != -1:
        found.append(path[: end + 1])
        end = path.find("/", end + 1)
    return found


def head_of(pattern: str) -> str:
    """
    Return the folders at the start of a pattern that have no wildcard: every file the pattern matches
    is under them. A saved pattern names its bucket in full, so its head is at least the bucket; one
    stored some other way may have an empty head, and is then tried for every request.

    Example: "b/sub-*/anat/*.nii" -> "b/"; "b/f/**/*.nii" -> "b/f/"; "b/f/*.nii" -> "b/f/"
    """
    head = ""
    for part in pattern.split("/")[:-1]:
        if any(character in part for character in WILDCARDS):
            break
        head += part + "/"
    return head


class Answer(Enum):
    """How much of what a requested path names an action reaches."""

    ALL = "all"
    # The folder itself, held on its own: nothing in it
    ITSELF = "itself"
    SOME = "some"
    NONE = "none"


class Reach:
    """
    What one walk found for a requested path: the policy actions held on all of what it names, on the
    folder itself only, and on some of it only. A policy for "*" counts for every action.

    Example: with only "b/f/*" held for read, reach("b/") answers SOME for read and NONE for write
    """

    __slots__ = ("all", "itself", "some")

    def __init__(self, held_all: set[str], held_itself: Set[str], held_some: Set[str]):
        self.all = held_all
        self.itself = held_itself
        self.some = held_some

    def answer(self, action: str) -> Answer:
        """Return ALL, ITSELF, SOME or NONE for an action."""
        allowed_by = _actions(action)
        if not self.all.isdisjoint(allowed_by):
            return Answer.ALL
        if not self.itself.isdisjoint(allowed_by):
            return Answer.ITSELF
        if not self.some.isdisjoint(allowed_by):
            return Answer.SOME
        return Answer.NONE


class Node:
    """
    What the user holds at one path: ``subtree``, actions on everything below this folder ("b/f/*", or
    "*" at the root); ``exact``, on the path itself (a file, or a folder on its own); ``below``, actions
    for which something is held at or further down; ``patterns``, the patterns whose head is this
    folder, each with its actions.
    """

    __slots__ = ("subtree", "exact", "below", "patterns")

    def __init__(self):
        self.subtree: set[str] = set()
        self.exact: set[str] = set()
        self.below: set[str] = set()
        self.patterns: dict[str, set[str]] = {}


class PolicyIndex:
    """
    Decide for the policies of one user on one storage instance, given as (path, action) pairs.

    Example: PolicyIndex([("b/f/*", "read")]).covers("b/f/x.nii", "read") -> True
    """

    def __init__(self, policies: Iterable[tuple[str, str]]):
        # Every folder above a node is a node too, so a missing key means nothing is held there or
        # below, and a walk stops there
        self._nodes: dict[str, Node] = {"": Node()}
        for path, action in policies:
            if path == ALL:
                self._node("").subtree.add(action)
            elif is_pattern(path):
                head = head_of(path)
                self._node(head).patterns.setdefault(path, set()).add(action)
                # A folder at or above the head leads to the pattern's files, unless it has an empty
                # part ("b//"): that names another object, which no pattern covers
                for folder in folders_of(head):
                    if "//" not in folder:
                        self._node(folder).below.add(action)
            else:
                if path.endswith("/" + ALL):
                    self._node(path.removesuffix(ALL)).subtree.add(action)
                else:
                    self._node(path).exact.add(action)
                # A folder leads to a file or folder policy whose path starts with it (AC-1)
                for folder in folders_of(path):
                    self._node(folder).below.add(action)

    def _node(self, path: str) -> Node:
        """Return the node at a path, adding it and every folder above it if they're missing."""
        node = self._nodes.get(path)
        if node is None:
            node = Node()
            self._nodes[path] = node
            for folder in folders_of(path):
                self._nodes.setdefault(folder, Node())
        return node

    def reach(self, path: str, action: str | None = None) -> Reach:
        """
        Return what the user holds on a requested file or folder, for every action: walk from the root
        down the path's folders, one lookup each, and stop at the first that leads to nothing. Given an
        action, patterns held only for other actions aren't tried.

        Example: with "b/f/*" held for read, reach("b/f/a/x.nii").all is {"read"}
        """
        allowed_by = None if action is None else _actions(action)
        is_folder = path.endswith("/")
        held_all: set[str] = set()
        held_itself: set[str] = set()
        held_some: set[str] = set()
        key = ""
        end = -1
        while True:
            node = self._nodes.get(key)
            if node is None:
                break
            held_all |= node.subtree
            at_path = key == path
            if at_path:
                # Taken before the patterns: a pattern filed at the folder itself is then already found
                if is_folder:
                    # A folder held on its own is held itself, not with what's in it
                    held_itself |= node.exact
                    held_some |= node.below
                else:
                    held_all |= node.exact
            for pattern, actions in node.patterns.items():
                if allowed_by is not None and actions.isdisjoint(allowed_by):
                    continue
                if is_folder:
                    # A pattern covers files only: a folder leads to some of its files or to none
                    found = held_all | held_itself | held_some
                    if not actions <= found and policy_paths.leads_to(path, pattern):
                        held_some |= actions
                elif not actions <= held_all and policy_paths.grants(pattern, path):
                    held_all |= actions
            if at_path:
                break
            end = path.find("/", end + 1)
            if end == -1:
                key = path
            else:
                key = path[: end + 1]
        if not held_itself and not held_some:
            return Reach(held_all, NOTHING, NOTHING)
        return Reach(held_all, held_itself - held_all, held_some - held_all - held_itself)

    def covers(self, request: str, action: str) -> bool:
        """
        Return whether a policy for ``action``, or for every action ("*"), covers the request: anything
        but NONE, what policy_paths.covers() says over each of the user's policies in turn.

        Example: ("b/", "read") with only "b/f/*" held for read -> True: the folder leads to it
        """
        return self.reach(request, action).answer(action) is not Answer.NONE

    def grants(self, request: str, action: str) -> bool:
        """
        Return whether a held policy grants the requested path itself: ALL or ITSELF.

        Example: ("b/f/a/x.nii", "read") with "b/f/*" held for read -> True; ("b/", "read") -> False
        """
        return self.reach(request, action).answer(action) in (Answer.ALL, Answer.ITSELF)


def _actions(action: str) -> tuple[str, ...]:
    """
    Return the policy actions that allow an action: its own, and "*" for every action.

    Example: "read" -> ("read", "*"); "*" -> ("*",)
    """
    if action == ALL:
        return (ALL,)
    return (action, ALL)
