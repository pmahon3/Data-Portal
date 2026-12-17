"""
A policy path is matched against the whole path of a file or folder, as a glob: "*" is any run of
characters inside one name, hidden names included, never a "/"; "**" is any number of folders, written
as a whole part of the path; "?" is one character and "[...]" one of the characters listed, in every path.
So "bucket/path/file.txt" is one file, "bucket/folder/*" what is directly in a folder,
"bucket/folder/**" a folder at any depth, "bucket/folder/**/*.nii" an ending at any depth and "**"
everything. Nothing else is special: "{a,b}" means those characters. A permission reaches only the
depth it is written to: "bucket/folder/*" names the subfolders of folder, which are shown, and nothing
inside them.

Two questions are asked of a policy's path, by model.conf for every decision and by the file tree for
the user's own policies: does it grant the requested file or folder itself (grants), and is a folder on
the way to something it grants (leads_to). A path without "*", "?" or "[" is compared as text, and any
other is matched by wcmatch. The save check keeps every other kind of path out of the policy store.

Requirements: AC-1, AC-5, AC-6 (docs/requirements/access-control.md).
"""

from __future__ import annotations

from functools import lru_cache

# wcmatch directly, not casbin's globMatch: pycasbin compiles its glob with fixed flags (GLOBSTAR | BRACE), so
# "*" and "**" skip hidden names and "{a,b}" means a or b. Changing that means recompiling with other flags,
# which pycasbin doesn't allow, so matches() compiles with the flags these paths need.
from wcmatch import glob

# How many compiled patterns one process keeps (about 1.1 KB each, so about 18 MB at most). Each pattern policy
# needs about 3 to 5: the pattern, and the shorter patterns leads_to() tries. Shared by every user, so it
# should hold every pattern in use: a pattern dropped and needed again is recompiled, about 7 to 57 µs
# against about 1.4 µs when kept.
PATTERN_CACHE_SIZE = 16384


class InvalidPolicyPathError(ValueError):
    """Raised when a policy path is not one that can be saved."""


ANY_DEPTH = "**"
PATTERN_CHARACTERS = frozenset("*?[")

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
    "A policy path is a file (bucket/path/file.txt), what is directly in a folder (bucket/folder/*), "
    "a folder at any depth (bucket/folder/**), ** for everything, or a pattern (bucket/folder/*.nii, "
    "bucket/folder/**/*.nii)."
)


def saved_policy_path(path: str) -> str:
    """
    Return the path to store for a new policy. Raises InvalidPolicyPathError, with the reason, for
    any other path.

    Example: "/bucket/study/**" -> "bucket/study/**"; "bucket/study/.*" -> InvalidPolicyPathError
    """
    if path != path.strip():
        raise InvalidPolicyPathError(f"{SHAPE} It can't start or end with a space.")
    # Requests are checked against "bucket/key", so a leading "/" would match nothing
    path = path.lstrip("/")
    if not path:
        raise InvalidPolicyPathError(f"{SHAPE} It's empty.")
    if path == ANY_DEPTH:
        return path
    parts = path.split("/")
    # The form the policy form used to suggest: as a pattern it would cover only hidden names
    if ".*" in parts:
        raise InvalidPolicyPathError(
            f"{SHAPE} '.*' is a regular expression; write a folder as 'folder/**' and everything as '**'."
        )
    if PATTERN_CHARACTERS & set(parts[0]):
        raise InvalidPolicyPathError(
            f"{SHAPE} The bucket is named in full; '**' on its own covers every bucket."
        )
    for part in parts:
        if part in ("", ".", ".."):
            raise InvalidPolicyPathError(f"{SHAPE} It can't contain empty, '.' or '..' parts, or end in '/'.")
        if ANY_DEPTH in part and part != ANY_DEPTH:
            raise InvalidPolicyPathError(
                f"{SHAPE} '**' is a whole part of the path, as in 'folder/**/*.nii'."
            )
    if "," in path or not has_matched_brackets(path) or any(ord(character) < 32 for character in path):
        raise InvalidPolicyPathError(
            f"{SHAPE} It can't contain a comma, an unmatched bracket or control characters; "
            "a file named that way can be granted through its folder."
        )
    return path


def is_pattern(policy: str) -> bool:
    """
    Return whether a policy path is a glob pattern: it has a "*", "?" or "[". Any other is compared as text.

    Example: "b/f/*" -> True; "b/f/x?.nii" -> True; "b/f/x.nii" -> False
    """
    return not PATTERN_CHARACTERS.isdisjoint(policy)


@lru_cache(maxsize=PATTERN_CACHE_SIZE)
def matches(pattern: str):
    """
    Return the compiled matcher for a pattern, compiled once per process: "**" is any number of
    folders, "*" matches hidden names too, and letter case counts whatever the platform.
    """
    return glob.compile(pattern, flags=glob.GLOBSTAR | glob.CASE | glob.DOTGLOB).match


def names_another_path(path: str) -> bool:
    """
    Return whether a requested path has an empty, "." or ".." part: it names another object
    ("bucket//f/x.nii"), or on POSIX storage climbs out of the folder it names, so no pattern covers it.

    Example: "b/f/../x.nii" -> True; "b//f/" -> True; "b/f/" -> False
    """
    return any(part in ("", ".", "..") for part in path.rstrip("/").split("/"))


def grants(policy: str, request: str) -> bool:
    """
    Return whether a policy grants the requested path itself: a file, or a folder ("bucket/f/a/") the
    policy names.

    Example: ("b/f/**", "b/f/a/x.nii") -> True; ("b/f/*", "b/f/a/x.nii") -> False
    Example: ("b/f/*", "b/f/a/") -> True; ("b/f/x.nii", "b/f/") -> False
    """
    # A path without pattern characters names one file, compared as text
    if not is_pattern(policy):
        return request == policy
    # "?" and "[...]" can match "." or "..", so no request with such a part, or an empty one
    if names_another_path(request):
        return False
    # The whole path matches the pattern: a "*" stays in one name, so the policy reaches only the depth
    # it is written to
    return matches(policy)(request)


def leads_to(folder: str, policy: str) -> bool:
    """
    Return whether a folder ("bucket/f/") leads to something a policy grants: read as a policy
    ("bucket/f/**"), the folder would cover something the policy names.

    Example: ("b/", "b/f/x.nii") -> True; ("b/sub-01/", "b/sub-*/anat*.txt") -> True
    Example: ("b/g/", "b/f/*") -> False
    """
    if not folder.endswith("/"):
        return False
    # A file policy: the folder leads to it if the policy's path starts with the folder's
    if not is_pattern(policy):
        return policy.startswith(folder)
    # A folder with an empty, "." or ".." part names another, which no pattern covers
    if names_another_path(folder):
        return False
    # A glob matches whole paths only, so "b/sub-01" doesn't match "b/sub-*/anat*.txt" though
    # "b/sub-01/anat1.txt" does. The folder leads to the pattern's files if it matches the pattern cut
    # short at some depth ("b", then "b/sub-*")
    parts = policy.split("/")
    return any(matches("/".join(parts[:depth]))(folder[:-1]) for depth in range(1, len(parts)))

