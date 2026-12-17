"""
The two questions asked of a policy's path, which is a regex matched from the start of the requested path

model.conf calls both for every decision, and the file tree for the user's own policies.
"""

from casbin.util import regex_match


def grants(policy: str, request: str) -> bool:
    """
    Return whether a policy grants the requested path itself, file or folder.

    Example: ("bucket/folder/.*", "bucket/folder/file.txt") -> True
    Example: ("bucket/folder/file.txt", "bucket/folder/") -> False
    """
    return regex_match(request, policy)


def leads_to(folder: str, policy: str) -> bool:
    """
    Return whether a folder is on the way to something a policy grants. A file leads nowhere.

    Example: ("bucket/folder/", "bucket/folder/file.txt") -> True
    Example: ("bucket/folder/subfolder/", "bucket/folder/file.txt") -> False
    """
    return folder.endswith("/") and regex_match(policy, folder + ".*")
