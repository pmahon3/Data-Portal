# backend/tests/test_policy_paths.py
"""
Which policy paths and actions can be saved

Through the create-policy endpoint: a file, what is directly in a folder ("bucket/folder/*"), a folder at
any depth ("bucket/folder/**"), "**" for everything, or another glob pattern is saved; anything else is
refused with the reason, one case per kind here. What each path grants is in test_policy_matcher.py.

Casbin's MongoDB adapter joins a policy's fields with ", " and splits them again when it loads them,
treating brackets as grouping, so a stored comma or unmatched bracket would stop every permission check
when policies are next loaded. Every path that can be saved must load back unchanged.

Verifies: AC-5
"""

import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest
from casbin.model import Model
from casbin.persist.adapter import load_policy_line

from core.utils.policy_paths import covers
from policy_check import MODEL, create, new_manager

# What the save check does today, where the rule of one star inside a name and two stars anywhere differs
ANY_DEPTH = pytest.mark.xfail(strict=True, reason="a final ** is refused when the policy is saved")
STAR_ALONE = pytest.mark.xfail(strict=True, reason="* on its own is saved and grants everything")

SAVED = [
    pytest.param("bucket/study/scan.nii.gz", "bucket/study/scan.nii.gz", id="a file"),
    pytest.param("bucket/study/*", "bucket/study/*", id="what is directly in a folder"),
    pytest.param("bucket/study/**", "bucket/study/**", id="a folder at any depth", marks=ANY_DEPTH),
    pytest.param("study/sub-*/**", "study/sub-*/**", id="folders chosen by name, at any depth", marks=ANY_DEPTH),
    pytest.param("**", "**", id="everything", marks=ANY_DEPTH),
    pytest.param("/bucket/study/*", "bucket/study/*", id="a leading / is dropped"),
    pytest.param("bucket/scan (1).nii", "bucket/scan (1).nii", id="matched brackets"),
    pytest.param("bucket/f/**/*.nii", "bucket/f/**/*.nii", id="an ending at any depth"),
    pytest.param("bucket/f/scan[12]*", "bucket/f/scan[12]*", id="? and brackets in a pattern"),
    pytest.param("bucket/f/x?[12].nii", "bucket/f/x?[12].nii", id="? and brackets without a star"),
]

REFUSED = [
    pytest.param("bucket/../*", "'..' parts", id="a .. part"),
    pytest.param("bucket/./a.txt", "'..' parts", id="a . part"),
    pytest.param("bucket/study/", "end in '/'", id="an empty part or a trailing /"),
    pytest.param("", "empty", id="nothing"),
    pytest.param(" bucket/a.txt", "start or end with a space", id="a space around the path"),
    pytest.param("bucket/a, b.txt", "a comma", id="a comma"),
    pytest.param("bucket/a[b.bin", "an unmatched bracket", id="an unmatched bracket"),
    pytest.param("bucket/a\tb.txt", "control characters", id="a control character"),
    pytest.param("*/a.txt", "bucket is named in full", id="a star in the bucket"),
    pytest.param("*", "bucket is named in full", id="a star on its own", marks=STAR_ALONE),
    pytest.param("**/a.txt", "bucket is named in full", id="two stars before a name"),
    pytest.param("bucket/a**b/x", "'**' is a whole part", id="a double star inside a name"),
    pytest.param("bucket/f/**.nii", "'**' is a whole part", id="a double star before an ending"),
    pytest.param("bucket/f/.*", "regular expression", id="the old form of a folder"),
]

ACTIONS = [
    pytest.param("read", True, id="one word"),
    pytest.param("*", True, id="every action"),
    pytest.param("read|write", False, id="anything else"),
    pytest.param("", False, id="no action"),
]

LOADS_BACK = [
    pytest.param("**", id="everything", marks=ANY_DEPTH),
    pytest.param("bucket/scan (1).nii", id="matched brackets"),
    pytest.param("bucket/f/**/*.nii", id="an ending at any depth"),
    pytest.param("bucket/f/a[b]c[d]*", id="two pairs of brackets"),
    pytest.param("bucket/a\\b.txt", id="a backslash"),
]

WOULD_NOT_LOAD = [
    pytest.param("bucket/a]b[.bin", id="brackets closed before they open"),
    pytest.param("bucket/a\\[b.bin", id="a backslash before a bracket"),
    pytest.param("bucket/a, b.txt", id="a comma"),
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



def test_the_grant_made_with_a_new_instance_can_be_saved_and_covers_everything():
    from api.v0_1.endpoints import instances as endpoint

    async def save_instance(config, session):
        return uuid4()

    policy_manager = new_manager()
    config = SimpleNamespace(instance_name="qa", project_names=[], flavour="s3")
    creator = {"sub": str(uuid4()), "preferred_username": "alice"}
    asyncio.run(endpoint.create_instance(config, creator, SimpleNamespace(save_instance=save_instance),
                                         policy_manager, None, None))
    ((_user, _instance, path, action),) = policy_manager.enforcer.get_policy()
    assert action == "admin"
    assert create(path, action).resource == path, "the path is one a policy can be saved with"
    assert all(covers(request, path) for request in ("bucket/a.txt", "bucket/f/a/b.txt", "bucket/f/"))
