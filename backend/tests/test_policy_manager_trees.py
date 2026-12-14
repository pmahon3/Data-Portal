# backend/tests/test_policy_manager_trees.py
"""
The policy manager decides from each user's policy tree: it must answer as before, never stay out of
date after a change, rebuild only the trees a change touches, and stay within the timing targets
however many policies are stored.

Verifies: AC-1, AC-5, AC-11 (docs/requirements/access-control.md)
"""

import random
import sys
import threading
import time
from uuid import uuid4

import pytest

from core.services.policies.models import Policy
from core.utils.policy_paths import covers, is_safe_request_path
from tests.policy_check import INSTANCE, USER, granted

def _policy(resource: str, action: str = "read", user=USER, instance=INSTANCE) -> Policy:
    return Policy(user_uuid=user, instance_uuid=instance, resource=resource, action=action)


NO_TREES = "the policy manager matches a path against every stored policy, through Casbin's matcher"


def _decides(policy_manager, resource: str, action: str = "read") -> bool:
    policy = Policy(user_uuid=USER, instance_uuid=INSTANCE, resource=resource, action=action)
    by_routes = policy_manager.validate_policy(policy)
    by_tree = action in policy_manager.get_allowed_actions(USER, INSTANCE, resource, [action])
    assert by_routes is by_tree
    return by_routes


def test_a_policy_removed_through_the_manager_stops_allowing_at_once():
    policy_manager = granted(("read", "b/f/*"))
    assert _decides(policy_manager, "b/f/x.nii")
    policy_manager.remove_policy(_policy("b/f/*"))
    assert not _decides(policy_manager, "b/f/x.nii")
    assert not _decides(policy_manager, "b/")


def test_another_users_change_leaves_a_decision_as_it_was():
    policy_manager = granted(("read", "b/f/*"))
    assert _decides(policy_manager, "b/f/x.nii")
    policy_manager.add_policy(_policy("b/f/x.nii", "write", user=uuid4()))
    assert _decides(policy_manager, "b/f/x.nii")
    assert not _decides(policy_manager, "b/f/x.nii", "write")


@pytest.mark.xfail(strict=True, raises=AttributeError, reason=NO_TREES)
def test_a_change_for_another_user_leaves_this_users_tree_as_it_was(monkeypatch):
    policy_manager = granted(("read", "b/f/*"))
    assert _decides(policy_manager, "b/f/x.nii")
    built = []
    manager_module = sys.modules[type(policy_manager).__module__]

    class Counting(manager_module.PolicyTree):
        def __init__(self, policies):
            policies = list(policies)
            built.append(policies)
            super().__init__(policies)

    monkeypatch.setattr(manager_module, "PolicyTree", Counting)
    policy_manager.add_policy(_policy("b/g/*", user=uuid4()))
    theirs = _policy("b/h/*", user=uuid4())
    policy_manager.add_policy(theirs)
    policy_manager.remove_policy(theirs)
    policy_manager.add_policy(_policy("b/f/*", instance=uuid4()))
    assert _decides(policy_manager, "b/f/x.nii")
    assert not _decides(policy_manager, "b/g/x.nii")
    assert built == []
    # A change for this user builds this user's tree again, once
    policy_manager.add_policy(_policy("b/g/*"))
    assert _decides(policy_manager, "b/g/x.nii") and _decides(policy_manager, "b/f/x.nii")
    assert len(built) == 1


def test_every_change_the_manager_makes_is_seen_at_the_next_check():
    elsewhere = uuid4()
    policy_manager = granted(("read", "b/f/*"))
    policy_manager.add_policy(_policy("b/f/*", instance=elsewhere))

    def on(instance, path):
        return policy_manager.validate_policy(_policy(path, instance=instance))

    steps = [
        (lambda: policy_manager.add_policy(_policy("b/g/*")), {"b/g/x": True}),
        (lambda: policy_manager.add_policies([_policy("b/h/*"), _policy("b/k/*", user=uuid4())]),
         {"b/h/x": True, "b/k/x": False}),
        (lambda: policy_manager.remove_policy(_policy("b/g/*")), {"b/g/x": False, "b/f/x": True}),
        (lambda: policy_manager.remove_policies([_policy("b/h/*")]), {"b/h/x": False}),
    ]
    assert _decides(policy_manager, "b/f/x") and on(elsewhere, "b/f/x")
    for number, (change, expected) in enumerate(steps):
        change()
        for path, allowed in expected.items():
            assert _decides(policy_manager, path) is allowed, (number, path)
        assert on(elsewhere, "b/f/x") and not on(elsewhere, "b/g/x"), number
    # Every policy of the user, on every instance
    policy_manager.remove_user_policy_store(USER)
    assert not _decides(policy_manager, "b/f/x")
    assert not on(elsewhere, "b/f/x")


@pytest.mark.xfail(strict=True, raises=AttributeError, reason=NO_TREES)
def test_a_folder_operation_decides_its_files_in_one_call_as_one_check_each_would():
    policy_manager = granted(("read", "b/f/*"), ("read", "b/g/*.nii"), ("write", "b/h/x.txt"))
    paths = ["b/f/a.txt", "b/g/a.nii", "b/g/a.txt", "b/h/x.txt", "b/f/../h/x.txt", "b/f/", "b/zz/a", "b//f/a.txt"]
    for action in ("read", "write"):
        one_each = [
            policy_manager.validate_policy(Policy(user_uuid=USER, instance_uuid=INSTANCE, resource=path, action=action))
            for path in paths
        ]
        assert policy_manager.validate_resources(USER, INSTANCE, paths, action) == one_each
        assert any(one_each) and not all(one_each)


def test_checks_running_beside_changes_end_on_the_last_change():
    policy_manager = granted(("read", "b/keep/*"))
    errors = []

    def change():
        try:
            for _ in range(300):
                policy_manager.add_policy(_policy("b/f/*"))
                policy_manager.remove_policy(_policy("b/f/*"))
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    def check():
        try:
            for _ in range(3000):
                assert _decides(policy_manager, "b/keep/x.nii")
                _decides(policy_manager, "b/f/x.nii")
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    threads = [threading.Thread(target=change), threading.Thread(target=check), threading.Thread(target=check)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert not _decides(policy_manager, "b/f/x.nii")
    assert _decides(policy_manager, "b/keep/x.nii")


@pytest.mark.xfail(strict=True, raises=AttributeError, reason=NO_TREES)
def test_a_walker_answers_as_get_allowed_actions_does_for_every_path_it_is_asked():
    rng = random.Random(20261215)
    policies = [("read", "b/f/*"), ("write", "b/f/*.nii"), ("*", "b/g/**"), ("read", "b/h/x.txt"), ("write", "**/raw")]
    policy_manager = granted(*policies)
    walk = policy_manager.walker(USER, INSTANCE, ["read", "write"])
    names = ["b", "f", "g", "h", "x.txt", "a.nii", "raw", "..", ""]
    for _ in range(2000):
        path = "/".join(rng.choice(names) for _ in range(rng.randint(1, 4)))
        path += "/" if rng.random() < 0.4 else ""
        actions = rng.choice([None, ["read"], ["write", "read", "write"]])
        expected = policy_manager.get_allowed_actions(USER, INSTANCE, path, actions or ["read", "write"])
        assert walk.allowed_actions(path, actions) == expected, path
        assert expected == ([action for action in dict.fromkeys(actions or ["read", "write"])
                             if any(held in (action, "*") and covers(path, policy) for held, policy in policies)]
                            if is_safe_request_path(path) else [])


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=NO_TREES)
@pytest.mark.parametrize("grant", ["b/study/sub-{:04d}/**", "b/study/sub-{:04d}/anat/*"],
                         ids=["a folder at any depth", "what is directly in a folder"])
def test_a_decision_stays_within_the_targets_with_ten_thousand_policies_stored(grant):
    # AC-11 (proposed targets): one check under 1 ms, a 10,000-entry listing under 200 ms and a
    # 100,000-file folder under 1 s, for a user holding thousands of policies
    held = [("read", grant.format(number)) for number in range(1000)]
    held += [("read", f"b/study/sub-{number:04d}/*/*.nii") for number in range(100)]
    policy_manager = granted(*held)
    for _ in range(9 * 1000):
        policy_manager.add_policy(_policy(grant.format(1), user=uuid4()))
    files = [f"b/study/sub-{number % 2000:04d}/anat/t{number}.nii" for number in range(100_000)]
    _decides(policy_manager, files[0])

    # One check, each path on its own; given up after a second, so a slow check fails quickly
    start, checked = time.perf_counter(), 0
    for path in files[:1000]:
        _decides(policy_manager, path)
        checked += 1
        if time.perf_counter() - start > 1:
            break
    one_check = (time.perf_counter() - start) / checked / 2
    assert one_check < 0.001, one_check

    # A listing and a folder, as the file tree reads them: each path after the folder it is in
    walk = policy_manager.walker(USER, INSTANCE, ["read"])
    start = time.perf_counter()
    for path in files[:10_000]:
        walk.allowed_actions(path)
    listing = time.perf_counter() - start
    walk = policy_manager.walker(USER, INSTANCE, ["read"])
    start = time.perf_counter()
    answers = [walk.allowed_actions(path) for path in files]
    folder = time.perf_counter() - start
    # A folder operation (a download or a delete): every file at once, as the storage routes ask
    start = time.perf_counter()
    operation = policy_manager.validate_resources(USER, INSTANCE, files, "read")
    operation_time = time.perf_counter() - start

    # The grants reach the files of the first 1,000 participants: half of them, allowed through the grant
    assert sum("read" in answer for answer in answers) == 50_000
    assert operation == ["read" in answer for answer in answers]
    assert listing < 0.2, listing
    assert folder < 1.0, folder
    assert operation_time < 1.0, operation_time
