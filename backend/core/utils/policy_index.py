"""
One user's policies on one storage instance, indexed by path prefix, so a decision costs a few lookups
per folder in the requested path however many policies are stored.

The index is the prefix tree of the policies' paths, kept as sets of prefixes, and answers covers()'s
two questions from opposite ends of it: grants (walk up from the request: is a folder on its path
held?) and leads_to (walk down from a folder: is anything held below it?). Three shapes are looked up
without matching: ** (everything), folder/** (the folder at any depth: one of the request's folders) and
folder/* (what is directly in the folder: the request's parent folder). Any other pattern is filed by
the folders before its first wildcard and by the file ending every name it matches has, and is still
decided by policy_paths.grants() and leads_to(), so the index answers as covers() does over every policy.

Requirements: AC-1, AC-5, AC-11 (docs/requirements/access-control.md).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

from core.utils import policy_paths
from core.utils.policy_paths import ANY_DEPTH, is_pattern

# The policy action allowing every action
EVERY_ACTION = "*"
# Characters that can make a part of a pattern match something other than itself. A "\" is counted too:
# a pattern's head stopping early only costs a little speed, one running on too far would deny.
WILDCARDS = "*?[\\"
# Characters after which a pattern's last part is matched as written: the text after the last of them.
# "]" is counted, closing "[...]"; so is "[", for one written without its "]".
ENDING_STOPS = "*?[]\\"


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


def parent_of(path: str) -> str:
    """
    Return the folder a file or folder is directly in, or "" for a path with no folder.

    Example: "b/f/x.nii" -> "b/f/"; "b/f/a/" -> "b/f/"; "b/" -> ""
    """
    cut = path.rstrip("/").rfind("/")
    return path[: cut + 1]


def folder_grant(path: str) -> tuple[str, str] | None:
    """
    Return the folder and the last part of a grant on what is directly in a folder ("*") or on a
    folder at any depth ("**"), or None for any other path. The folder must be written without a
    wildcard or an empty part; anything else is a pattern.

    Example: "b/f/*" -> ("b/f/", "*"); "b/f/**" -> ("b/f/", "**"); "b/*/x/*" -> None; "b//f/*" -> None
    """
    folder, slash, last = path.rpartition("/")
    if not slash or last not in ("*", ANY_DEPTH) or "" in folder.split("/"):
        return None
    if any(character in folder for character in WILDCARDS):
        return None
    return folder + "/", last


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


def ending_of(name: str) -> str | None:
    """
    Return the file ending of a path's last part, a folder's name included: the text after its last ".",
    or None without one.

    Example: "b/f/t1.nii.gz" -> "gz"; "b/f/x." -> ""; "b/f/README" -> None; "b/f/x.nii/" -> "nii"
    """
    name = name.removesuffix("/")
    name = name[name.rfind("/") + 1:]
    dot = name.rfind(".")
    if dot == -1:
        return None
    return name[dot + 1:]


def ending_needed(pattern: str) -> str | None:
    """
    Return the file ending every file a pattern matches has, or None if the pattern doesn't fix one. The
    text after the last wildcard of the pattern's last part ends every name it matches, letter case
    included (policy_paths matches with case counting), so if that text has a "." its ending is theirs.

    Example: "b/**/*.nii" -> "nii"; "b/*.nii.gz" -> "gz"; "b/sub-*/x.json" -> "json"
    Example: "b/*.[nN]ii" -> None; "b/f/x?" -> None; "b/*.tar.*" -> None
    """
    last = pattern[pattern.rfind("/") + 1:]
    cut = max(last.rfind(character) for character in ENDING_STOPS)
    return ending_of(last[cut + 1:])


class PolicyIndex:
    """
    Decide for the policies of one user on one storage instance, given as (path, action) pairs.

    Example: PolicyIndex([("b/f/*", "read")]).covers("b/f/x.nii", "read") -> True
    """

    def __init__(self, policies: Iterable[tuple[str, str]]):
        # Per action: held on everything ("**"); files, by path; folders at any depth ("b/f/**") and what
        # is directly in folders ("b/f/*"), by "b/f/"; patterns, by their head; and the folders on the
        # way to each, which open for that action (AC-1)
        self._everything: set[str] = set()
        self._files: dict[str, set[str]] = defaultdict(set)
        self._folders: dict[str, set[str]] = defaultdict(set)
        self._directly_in: dict[str, set[str]] = defaultdict(set)
        self._patterns: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        # Per action, the patterns again, by their head and the file ending they need (None: any)
        self._patterns_by_ending: dict[str, dict[tuple[str, str | None], list[str]]] = defaultdict(
            lambda: defaultdict(list)
        )
        self._above: dict[str, set[str]] = defaultdict(set)
        self._above_patterns: dict[str, set[str]] = defaultdict(set)
        for path, action in policies:
            if path == ANY_DEPTH:
                self._everything.add(action)
            elif not is_pattern(path):
                self._files[action].add(path)
                self._above[action].update(folders_of(path))
            elif (folder := folder_grant(path)) is not None:
                held = self._folders if folder[1] == ANY_DEPTH else self._directly_in
                held[action].add(folder[0])
                self._above[action].update(folders_of(folder[0]))
            else:
                head = head_of(path)
                self._patterns[action][head].append(path)
                self._patterns_by_ending[action][head, ending_needed(path)].append(path)
                self._above_patterns[action].update(folders_of(head))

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

        Example: ("b/f/a/x.nii", "read") with "b/f/**" held for read -> True; with "b/f/*" -> False
        """
        folders = folders_of(request)
        parent = parent_of(request)
        # Only a file is compared as text; nothing else grants a request with an empty part
        # (policy_paths.grants())
        empty_part = "//" in request
        for held in _actions(action):
            if request in self._files.get(held, ()):
                return True
            if empty_part:
                continue
            if held in self._everything:
                return True
            # A folder at any depth covers a request that starts with the folder: one of the request's
            # own; what is directly in a folder covers a request whose parent is that folder
            if not self._folders.get(held, set()).isdisjoint(folders):
                return True
            if parent in self._directly_in.get(held, ()):
                return True
            # A pattern can only match under its head, and only names with the ending it needs, so only
            # patterns filed at the request's folders for its ending, or for none, are tried. A folder is
            # matched by its name too (b/f/*.nii matches the folder b/f/x.nii/)
            patterns = self._patterns_by_ending.get(held)
            if patterns:
                ending = ending_of(request)
                endings = (None,) if ending is None else (None, ending)
                for folder in ["", *folders]:
                    for needed in endings:
                        for pattern in patterns.get((folder, needed), ()):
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
    if action == EVERY_ACTION:
        return (EVERY_ACTION,)
    return (action, EVERY_ACTION)
