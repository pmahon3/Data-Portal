"""
A policy path is a file ("bucket/path/file.txt"), a folder on its own ("bucket/folder/": the folder
itself, nothing in it; write on it allows creating directly in it), a folder and everything in it
("bucket/folder/*"), everything on the storage instance ("*"), or a glob pattern: any other path with a "*"
("bucket/folder/*.nii", "bucket/folder/**/*.nii", "study/sub-*/anat/*"). covers() says what a policy
path covers, for model.conf and the file tree alike: a file or folder is compared as text, and a pattern
is matched by wcmatch; in a pattern "*" is any run of characters in one name except a leading ".",
"**" any number of folders, "?" one character and "[...]" one of the characters listed. Nothing else
is special: "{a,b}" means those characters. The save checks keep every other
kind of path out of the policy store, and keep requests that could climb out of a folder out of
decisions.

Requirements: AC-1, AC-5, AC-6 (docs/requirements/access-control.md).
"""

from __future__ import annotations

from functools import lru_cache

from wcmatch import glob


class InvalidPolicyPathError(ValueError):
    """Raised when a policy path is not one that can be saved."""


class InvalidPolicyActionError(ValueError):
    """Raised when a policy action is not one word or "*"."""


ALL = "*"
ANY_DEPTH = "**"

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
    "A policy path is a file (bucket/path/file.txt), a folder on its own (bucket/folder/), a folder and "
    "everything in it (bucket/folder/*), * for everything, or a pattern (bucket/folder/*.nii, "
    "bucket/folder/**/*.nii)."
)


def saved_policy_path(path: str) -> str:
    """
    Return the path to store for a new policy. Raises InvalidPolicyPathError, with the reason, for
    any other path.

    Example: "/bucket/study/*" -> "bucket/study/*"; "bucket/study/" -> "bucket/study/"
    Example: "bucket/study/.*" -> InvalidPolicyPathError
    """
    if path != path.strip():
        raise InvalidPolicyPathError(f"{SHAPE} It can't start or end with a space.")
    # Requests are checked against "bucket/key", so a leading "/" would match nothing
    path = path.lstrip("/")
    if not path:
        raise InvalidPolicyPathError(f"{SHAPE} It's empty.")
    if path == ALL:
        return path
    parts = path.split("/")
    # A folder on its own ("bucket/folder/") ends in one "/" and is named in full; its parts are checked
    # as any other path's
    if len(parts) > 1 and parts[-1] == "":
        if ALL in path:
            raise InvalidPolicyPathError(f"{SHAPE} A folder on its own is named in full, with no '*'.")
        parts = parts[:-1]
    # The form the policy form used to suggest: as a pattern it would cover only hidden files
    if ".*" in parts:
        raise InvalidPolicyPathError(
            f"{SHAPE} '.*' is a regular expression; write a folder as 'folder/*' and everything as '*'."
        )
    if ALL in parts[0]:
        raise InvalidPolicyPathError(
            f"{SHAPE} The bucket is named in full; '*' on its own covers every bucket."
        )
    for part in parts:
        if part in ("", ".", ".."):
            raise InvalidPolicyPathError(f"{SHAPE} It can't contain empty, '.' or '..' parts.")
        if ANY_DEPTH in part and part != ANY_DEPTH:
            raise InvalidPolicyPathError(
                f"{SHAPE} '**' is a whole part of the path, as in 'folder/**/*.nii'."
            )
    if parts[-1] == ANY_DEPTH:
        raise InvalidPolicyPathError(f"{SHAPE} A folder and everything in it ends in '/*', not '/**'.")
    if "," in path or not has_matched_brackets(path) or any(ord(character) < 32 for character in path):
        raise InvalidPolicyPathError(
            f"{SHAPE} It can't contain a comma, an unmatched bracket or control characters; "
            "a file named that way can be granted through its folder."
        )
    return path


def saved_policy_action(action: str) -> str:
    """Return the action to store for a new policy: one lower-case word, or "*" for every action."""
    if action == ALL or (action.isalpha() and action.islower()):
        return action
    raise InvalidPolicyActionError("A policy's action is one word (e.g. 'read'), or * for every action.")


def is_pattern(policy: str) -> bool:
    """
    Return whether a policy path is a glob pattern: it has a "*" other than "*" on its own or one final "/*".

    Example: "b/f/*.nii" -> True; "b/sub-*/anat/*" -> True; "b/f/*" -> False; "*" -> False
    """
    return policy != ALL and ALL in policy.removesuffix("/" + ALL)


@lru_cache(maxsize=None)
def matches(pattern: str):
    """
    Return the compiled matcher for a pattern, compiled once per process: "**" is any number of
    folders, and letter case counts whatever the platform.
    """
    return glob.compile(pattern, flags=glob.GLOBSTAR | glob.CASE).match


def covers(request: str, policy: str) -> bool:
    """
    Return whether a policy path covers any path a request names: a file request ("bucket/a.txt") names
    itself, a folder request ("bucket/folder/") everything that could be under it. model.conf calls this
    for every decision, and the file tree for the user's own policies.

    Two questions: does the policy grant the request itself, and, for a folder, does the folder lead to
    something the policy grants. The second is the first turned round: the folder read as a policy
    ("bucket/folder/*") would cover something the policy names.

    Example: ("b/f/x.nii", "b/f/*.nii") -> True; ("b/f/x.txt", "b/f/*.nii") -> False
    Example: ("b/sub-01/anat/", "b/sub-*/anat/*") -> True; ("b/sub-01/func/", "b/sub-*/anat/*") -> False
    """
    # 1. The policy grants the request itself
    if grants(policy, request):
        return True
    # 2. The request is a folder on the way to something the policy grants
    return request.endswith("/") and leads_to(request, policy)


def grants(policy: str, request: str) -> bool:
    """
    Return whether a policy grants the requested path itself.

    Example: ("b/f/*", "b/f/a/x.nii") -> True; ("b/f/*.nii", "b/f/x.nii") -> True
    Example: ("b/f/x.nii", "b/f/") -> False
    """
    # A file or folder policy, compared as text
    if not is_pattern(policy):
        # A folder ("bucket/f/*") or everything ("*"): the "*" marks everything below, so the policy
        # covers any request that starts with what comes before it, at any depth
        if policy.endswith(ALL):
            return request.startswith(policy.removesuffix(ALL))
        # A file ("bucket/f/x.nii"): the policy covers that file only
        return request == policy
    # A pattern covers files only, and no request with an empty part ("bucket//f/x.nii"), which names
    # another object
    if request.endswith("/") or "//" in request:
        return False
    # A file request is covered if the whole path matches the pattern
    return matches(policy)(request)


def leads_to(folder: str, policy: str) -> bool:
    """
    Return whether a folder ("bucket/f/") leads to something a policy grants: read as a policy
    ("bucket/f/*"), the folder would cover something the policy names.

    Example: ("b/", "b/f/x.nii") -> True; ("b/sub-01/", "b/sub-*/anat*.txt") -> True
    Example: ("b/g/", "b/f/*") -> False
    """
    # A file or folder policy: the folder leads to it if the policy's path starts with the folder's
    if not is_pattern(policy):
        return policy.startswith(folder)
    # A folder with an empty part ("bucket//f/") names another object, which no pattern covers
    if "//" in folder:
        return False
    # A glob matches whole paths only, so "b/sub-01" doesn't match "b/sub-*/anat*.txt" though
    # "b/sub-01/anat1.txt" does. The folder leads to the pattern's files if it matches the pattern cut
    # short at some depth ("b", then "b/sub-*")
    parts = policy.split("/")
    return any(matches("/".join(parts[:depth]))(folder[:-1]) for depth in range(1, len(parts)))


def is_safe_request_path(path: str) -> bool:
    """
    Return whether a requested path can be decided at all: it has no ".." part, which on POSIX
    storage would climb out of the folder it names.

    Example: "bucket/shared/../secret.txt" -> False
    """
    return ".." not in path.split("/")
