# backend/tests/test_policy_paths.py
"""
Which policy paths and actions can be saved

Through the create-policy endpoint: a file, a folder and everything in it ("bucket/folder/*"), "*" for
everything, or a glob pattern is saved; anything else is refused with the reason, one case per kind
here. What each path grants is in test_policy_matcher.py.

Casbin's MongoDB adapter joins a policy's fields with ", " and splits them again when it loads them,
treating brackets as grouping, so a stored comma or unmatched bracket would stop every permission check
when policies are next loaded. Every path that can be saved must load back unchanged.

Verifies: AC-5
"""

import pytest
from casbin.model import Model
from casbin.persist.adapter import load_policy_line

from policy_check import MODEL, create

# Development saves policy paths as regular expressions
REGEX = pytest.mark.xfail(strict=True, reason="policy paths are saved as regular expressions")


def regex(*values, **kwargs):
    """A table row development gets wrong."""
    return pytest.param(*values, **kwargs, marks=REGEX)


SAVED = [
    pytest.param("bucket/study/scan.nii.gz", "bucket/study/scan.nii.gz", id="a file"),
    pytest.param("bucket/study/*", "bucket/study/*", id="a folder and everything in it"),
    regex("*", "*", id="everything"),
    regex("/bucket/study/*", "bucket/study/*", id="a leading / is dropped"),
    pytest.param("bucket/scan (1).nii", "bucket/scan (1).nii", id="matched brackets"),
    regex("bucket/f/**/*.nii", "bucket/f/**/*.nii", id="an ending at any depth"),
    pytest.param("bucket/f/scan[12]*", "bucket/f/scan[12]*", id="? and brackets in a pattern"),
]

REFUSED = [
    regex("bucket/../*", "'..' parts", id="a .. part"),
    regex("bucket/./a.txt", "'..' parts", id="a . part"),
    regex("bucket/study/", "end in '/'", id="an empty part or a trailing /"),
    regex("", "empty", id="nothing"),
    regex(" bucket/a.txt", "start or end with a space", id="a space around the path"),
    regex("bucket/a, b.txt", "a comma", id="a comma"),
    regex("bucket/a[b.bin", "an unmatched bracket", id="an unmatched bracket"),
    regex("bucket/a\tb.txt", "control characters", id="a control character"),
    regex("*/a.txt", "bucket is named in full", id="a star in the bucket"),
    regex("bucket/a**b/x", "'**' is a whole part", id="a double star inside a name"),
    regex("bucket/f/**", "ends in '/*'", id="a double star at the end"),
    regex("bucket/f/.*", "regular expression", id="the old form of a folder"),
]

ACTIONS = [
    pytest.param("read", True, id="one word"),
    pytest.param("*", True, id="every action"),
    regex("read|write", False, id="anything else"),
    regex("", False, id="no action"),
]

LOADS_BACK = [
    regex("*", id="everything"),
    pytest.param("bucket/scan (1).nii", id="matched brackets"),
    regex("bucket/f/**/*.nii", id="an ending at any depth"),
    pytest.param("bucket/f/a[b]c[d]*", id="two pairs of brackets"),
    pytest.param("bucket/a\\b.txt", id="a backslash"),
]

WOULD_NOT_LOAD = [
    pytest.param("bucket/a]b[.bin", id="brackets closed before they open"),
    regex("bucket/a\\[b.bin", id="a backslash before a bracket"),
    regex("bucket/a, b.txt", id="a comma"),
]


@pytest.mark.parametrize("path, saved", SAVED)
def test_a_file_a_folder_everything_and_a_pattern_can_be_saved(path, saved):
    assert create(path).resource == saved


@pytest.mark.parametrize("path, reason", REFUSED)
def test_anything_else_is_refused_with_the_reason(path, reason):
    refused = create(path)
    assert isinstance(refused, str) and reason in refused and "A policy path is" in refused


@pytest.mark.parametrize("action, ok", ACTIONS)
def test_an_action_is_one_word_or_everything(action, ok):
    saved = create("bucket/a.txt", action)
    assert (getattr(saved, "action", None) == action) is ok


@pytest.mark.parametrize("path", LOADS_BACK)
def test_every_path_that_can_be_saved_loads_back_unchanged(path):
    saved = create(path)
    assert not isinstance(saved, str), saved
    model = Model()
    model.load_model(str(MODEL))
    load_policy_line(", ".join(["p", str(saved.user_uuid), str(saved.instance_uuid), saved.resource, saved.action]),
                     model)
    assert model.get_policy("p", "p") == [[str(saved.user_uuid), str(saved.instance_uuid), path, "read"]]


@pytest.mark.parametrize("path", WOULD_NOT_LOAD)
def test_a_path_that_would_not_load_back_is_refused(path):
    assert isinstance(create(path), str)
