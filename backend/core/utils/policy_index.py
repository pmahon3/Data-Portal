"""
One user's policies on one storage instance, indexed by path prefix, so a decision costs a few lookups
per folder in the requested path however many policies are stored.

The index is the prefix tree of the policies' paths, kept as sets of prefixes, and answers covers()'s
two questions from opposite ends of it: grants (walk up from the request: is a folder on its path
held?) and leads_to (walk down from a folder: is anything held below it?). It only picks the policies
that could apply; a pattern is still decided by policy_paths.grants() and leads_to(), so the index
answers as covers() does over every policy.

Requirements: AC-1, AC-5, AC-11 (docs/requirements/access-control.md).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

from core.utils import policy_paths
from core.utils.policy_paths import is_pattern

# A policy on every path, and the action allowing every action
ALL = "*"

# Characters that can make a part of a pattern match something other than itself. A "\" is counted too:
# a pattern's head stopping early only costs a little speed, one running on too far would deny.
WILDCARDS = "*?[\\"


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


class PolicyIndex:
    """
    Decide for the policies of one user on one storage instance, given as (path, action) pairs.

    Example: PolicyIndex([("b/f/*", "read")]).covers("b/f/x.nii", "read") -> True
    """

    def __init__(self, policies: Iterable[tuple[str, str]]):
        # Per action: held on everything ("*"); files, by path; folders ("b/f/*"), by "b/f/"; patterns,
        # by their head; and the folders on the way to each, which open for that action (AC-1)
        self._everything: set[str] = set()
        self._files: dict[str, set[str]] = defaultdict(set)
        self._folders: dict[str, set[str]] = defaultdict(set)
        self._patterns: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        self._above: dict[str, set[str]] = defaultdict(set)
        self._above_patterns: dict[str, set[str]] = defaultdict(set)
        for path, action in policies:
            if path == ALL:
                self._everything.add(action)
            elif is_pattern(path):
                head = head_of(path)
                self._patterns[action][head].append(path)
                self._above_patterns[action].update(folders_of(head))
            elif path.endswith("/" + ALL):
                self._folders[action].add(path.removesuffix(ALL))
                self._above[action].update(folders_of(path))
            else:
                self._files[action].add(path)
                self._above[action].update(folders_of(path))

    def covers(self, request: str, action: str) -> bool:
        """
        Return whether a policy for ``action``, or for every action ("*"), covers the request: what
        covers() says over each of the user's policies in turn.

        Example: ("b/", "read") with only "b/f/*" held for read -> True: the folder leads to it
        """
        if self.grants(request, action):
            return True
        return request.endswith("/") and self.leads_to(request, action)

    def grants(self, request: str, action: str) -> bool:
        """
        Return whether a held policy grants the requested path itself: walk up the request's folders.

        Example: ("b/f/a/x.nii", "read") with "b/f/*" held for read -> True
        """
        folders = folders_of(request)
        for held in _actions(action):
            if held in self._everything:
                return True
            if request in self._files.get(held, ()):
                return True
            # A folder policy covers a request that starts with the folder: one of the request's own
            if not self._folders.get(held, set()).isdisjoint(folders):
                return True
            # A pattern can only match under its head, so only patterns filed at the request's
            # folders are tried
            patterns = self._patterns.get(held)
            if patterns:
                for folder in ["", *folders]:
                    for pattern in patterns.get(folder, ()):
                        if policy_paths.grants(pattern, request):
                            return True
        return False

    def leads_to(self, folder: str, action: str) -> bool:
        """
        Return whether a folder leads to something a held policy grants: walk down from the folder,
        which the prefixes gathered when the index was built answer in one lookup.

        Example: ("b/", "read") with "b/f/x.nii" held for read -> True; ("b/g/", "read") -> False
        """
        for held in _actions(action):
            if folder in self._above.get(held, ()):
                return True
            # A pattern's files are all under its head, so a folder above the head leads to them, and
            # a folder at or below it leads to them if a pattern filed at one of its folders says so
            patterns = self._patterns.get(held)
            if not patterns:
                continue
            if folder in self._above_patterns[held] and "//" not in folder:
                return True
            for above in ["", *folders_of(folder)]:
                for pattern in patterns.get(above, ()):
                    if policy_paths.leads_to(folder, pattern):
                        return True
        return False


def _actions(action: str) -> tuple[str, ...]:
    """
    Return the policy actions that allow an action: its own, and "*" for every action.

    Example: "read" -> ("read", "*"); "*" -> ("*",)
    """
    if action == ALL:
        return (ALL,)
    return (action, ALL)
