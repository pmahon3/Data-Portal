# backend/tests/glob_reference.py
"""
What a policy path covers, matched as one glob over the whole path: the reference the policy tree is
compared with in the tests. The backend decides from the policy tree (core/utils/policy_tree.py),
one name at a time; this matches whole paths with wcmatch, so the two are written independently.

A request with an empty, "." or ".." name is badly formed and nothing covers it; a policy the save
check would refuse grants nothing.

Verifies: AC-1, AC-5, AC-6 (docs/requirements/access-control.md)
"""

from functools import lru_cache

from wcmatch import glob

from core.utils.policy_paths import ANY_DEPTH, is_pattern

UNFORMED = ("", ".", "..")


@lru_cache(maxsize=None)
def matches(pattern: str):
    """Return the matcher for a whole path: "**" any number of folders, "*" hidden names too, case counts."""
    return glob.compile(pattern, flags=glob.GLOBSTAR | glob.CASE | glob.DOTGLOB).match


def well_formed_request(request: str) -> bool:
    """Return whether no name of a requested file or folder is empty, "." or "..".

    Example: "b/f/" -> True; "b//x" -> False; "/b/x" -> False
    """
    return not any(name in UNFORMED for name in request.removesuffix("/").split("/"))


def well_formed_policy(policy: str) -> bool:
    """Return whether the save check would let a policy path through as far as its names go.

    Example: "b/**/*.nii" -> True; "b/a**/x" -> False; "b/./x" -> False
    """
    parts = policy.split("/")
    if any(part in UNFORMED for part in parts):
        return False
    return not (is_pattern(policy) and any(ANY_DEPTH in part and part != ANY_DEPTH for part in parts))


def covers(request: str, policy: str) -> bool:
    """
    Return whether a policy path covers a request: it grants the path itself, or the request is a
    folder on the way to something it grants.

    Example: ("b/f/x.nii", "b/f/*.nii") -> True; ("b/f/a/", "b/f/*") -> True; ("b/f/a/x", "b/f/*") -> False
    """
    if not (well_formed_request(request) and well_formed_policy(policy)):
        return False
    return grants(policy, request) or (request.endswith("/") and leads_to(request, policy))


def grants(policy: str, request: str) -> bool:
    """Return whether a policy grants the requested file, or names the requested folder."""
    if not is_pattern(policy):
        return request == policy
    return bool(matches(policy)(request))


def leads_to(folder: str, policy: str) -> bool:
    """
    Return whether a folder leads to something a policy grants: it matches the policy cut short at some
    depth ("b", then "b/sub-*" for "b/sub-*/anat*.txt").
    """
    if not is_pattern(policy):
        return policy.startswith(folder)
    parts = policy.split("/")
    return any(matches("/".join(parts[:depth]))(folder[:-1]) for depth in range(1, len(parts)))


def decides(policies, request: str, action: str) -> bool:
    """Return whether some (path, action) policy for the action, or for every action, covers the request."""
    return any(held in (action, "*") and covers(request, path) for path, held in policies)
