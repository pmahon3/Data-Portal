"""
A policy path is a file ("bucket/path/file.txt"), a folder and everything in it ("bucket/folder/*"),
everything on the storage instance ("*"), or a glob pattern: any other path with a "*"
("bucket/folder/*.nii", "bucket/folder/**/*.nii", "study/sub-*/anat/*"). Casbin's keyMatch decides a
file or folder and its globMatch a pattern (model.conf); in a pattern "*" is any run of characters in
one name, "**" any number of folders, "?" one character and "[...]" one of the characters listed.
These checks keep every other kind of path out of the policy store, and keep requests that could
climb out of a folder out of decisions.

Requirements: AC-5, AC-6 (docs/requirements/access-control.md).
"""

from __future__ import annotations

import re

from casbin.util.builtin_operators import glob_match, key_match

ALL = "*"
ANY_DEPTH = "**"

# A path with a "*" other than "*" on its own or a final "/*" is a pattern. model.conf holds the same
# expression; Casbin's regexMatch anchors it at the start of the path.
PATTERN = ".*([*].*[*]|[*][^*]|[^/][*]$)"

# Casbin's MongoDB adapter joins a policy's fields with ", " and splits them again when it loads them,
# treating brackets as grouping. A path with a comma or an unmatched bracket would load as a different
# policy, or fail to load and stop every permission check. Matched brackets, as in "scan (1).nii", load.
PAIRS = {")": "(", "]": "["}


def has_matched_brackets(path: str) -> bool:
    """
    Return whether every bracket in the path is closed in order.

    Example: "scan (1).nii" -> True; "a[b.bin" -> False; "a)b.bin" -> False
    """
    open_brackets = []
    for character in path:
        if character in "([":
            open_brackets.append(character)
        elif character in PAIRS:
            if not open_brackets or open_brackets.pop() != PAIRS[character]:
                return False
    return not open_brackets


SHAPE = (
    "A policy path is a file (bucket/path/file.txt), a folder and everything in it (bucket/folder/*), "
    "* for everything, or a pattern (bucket/folder/*.nii, bucket/folder/**/*.nii)."
)


def saved_policy_path(path: str) -> str:
    """
    Return the path to store for a new policy. Raises ValueError, with the reason, for any other path.

    Example: "/bucket/study/*" -> "bucket/study/*"; "bucket/study/.*" -> ValueError
    """
    if path != path.strip():
        raise ValueError(f"{SHAPE} It can't start or end with a space.")
    # Requests are checked against "bucket/key", so a leading "/" would match nothing
    path = path.lstrip("/")
    if not path:
        raise ValueError(f"{SHAPE} It's empty.")
    if path == ALL:
        return path
    parts = path.split("/")
    # The form the policy form used to suggest: as a pattern it would cover only hidden files
    if ".*" in parts:
        raise ValueError(f"{SHAPE} '.*' is a regular expression; write a folder as 'folder/*' and everything as '*'.")
    if ALL in parts[0]:
        raise ValueError(f"{SHAPE} The bucket is named in full; '*' on its own covers every bucket.")
    for part in parts:
        if part in ("", ".", ".."):
            raise ValueError(f"{SHAPE} It can't contain empty, '.' or '..' parts, or end in '/'.")
        if ANY_DEPTH in part and part != ANY_DEPTH:
            raise ValueError(f"{SHAPE} '**' is a whole part of the path, as in 'folder/**/*.nii'.")
    if parts[-1] == ANY_DEPTH:
        raise ValueError(f"{SHAPE} A folder and everything in it ends in '/*', not '/**'.")
    if "," in path or not has_matched_brackets(path) or any(ord(character) < 32 for character in path):
        raise ValueError(
            f"{SHAPE} It can't contain a comma, an unmatched bracket or control characters; "
            "a file named that way can be granted through its folder."
        )
    return path


def saved_policy_action(action: str) -> str:
    """Return the action to store for a new policy: one lower-case word, or "*" for every action."""
    if action == ALL or (action.isalpha() and action.islower()):
        return action
    raise ValueError("A policy's action is one word (e.g. 'read'), or * for every action.")


def covers(request: str, policy: str) -> bool:
    """
    Return whether a policy path covers a requested path, as model.conf's matcher decides it: keyMatch
    for a file or folder, globMatch for a pattern, and a folder request ("bucket/folder/") on the way to
    what the policy covers, so it can be browsed. For the file tree, which reads the user's policies
    itself.

    Example: ("b/f/x.nii", "b/f/*.nii") -> True; ("b/f/x.txt", "b/f/*.nii") -> False; ("b/", "b/f/*.nii") -> True
    """
    if re.match(PATTERN, policy):
        if glob_match(request, policy):
            return True
    elif key_match(request, policy):
        return True
    return request.endswith("/") and (key_match(policy, request + ALL) or key_match(request, policy))


def is_safe_request_path(path: str) -> bool:
    """
    Return whether a requested path can be decided at all: it has no ".." part, which on POSIX
    storage would climb out of the folder it names.

    Example: "bucket/shared/../secret.txt" -> False
    """
    return ".." not in path.split("/")
