# backend/tests/test_policy_index.py
"""
The policy manager decides from an index of each user's policies: it must answer as covers() does over
every stored policy, never stay out of date after a change, and stay fast however many are stored.

Verifies: AC-1, AC-5, AC-11 (docs/requirements/access-control.md)
"""

import random
import threading
import time
from uuid import uuid4

from core.services.policies.models import Policy
from core.utils.policy_index import PolicyIndex, head_of
from core.utils.policy_paths import InvalidPolicyPathError, covers, saved_policy_path
from tests.policy_check import INSTANCE, USER, granted

ACTIONS = ["read", "write", "*"]
# Names chosen to sit close to each other: a pattern's characters, a hidden file, letter case,
# brackets and braces that mean themselves
NAMES = ["b", "c", "f", "g", "sub-01", "sub-02", "anat", ".hidden", "t1.nii", "T1.NII", "a?.txt",
         "x[1].nii", "{a,b}", "notes.txt"]
WILDS = ["*", "sub-*", "*.nii", "**", "?1.nii", "[ab]*", "t?.nii", "*.txt"]


def _random_policy(rng: random.Random) -> str | None:
    """Return a policy path as the save check leaves it, or None if it refuses the one drawn."""
    if rng.random() < 0.03:
        return "*"
    depth = rng.randint(1, 4)
    parts = [rng.choice(["b", "c"])]
    for _ in range(depth - 1):
        parts.append(rng.choice(WILDS) if rng.random() < 0.35 else rng.choice(NAMES))
    shape = rng.random()
    if shape < 0.3:
        parts.append("*")
    elif shape < 0.5:
        parts.append(rng.choice(WILDS))
    path = "/".join(parts)
    try:
        return saved_policy_path(path)
    except InvalidPolicyPathError:
        return None


def _random_request(rng: random.Random) -> str:
    """Return a requested file or folder, now and then with an empty part."""
    parts = [rng.choice(["b", "c"])] + [rng.choice(NAMES) for _ in range(rng.randint(0, 4))]
    path = "/".join(parts)
    if rng.random() < 0.05:
        path = path.replace("/", "//", 1)
    if rng.random() < 0.4 or len(parts) == 1:
        path += "/"
    return path


def _by_covers(policies: list[tuple[str, str]], request: str, action: str) -> bool:
    """What model.conf's matcher decides: some policy for the action, or for "*", covers the request."""
    for path, held in policies:
        if held in (action, "*") and covers(request, path):
            return True
    return False


def test_the_index_answers_as_covers_does_over_every_policy():
    rng = random.Random(20261208)
    checked = 0
    for _ in range(400):
        policies = []
        for _ in range(rng.randint(1, 8)):
            path = _random_policy(rng)
            if path is not None:
                policies.append((path, rng.choice(ACTIONS)))
        index = PolicyIndex(policies)
        for _ in range(150):
            request = _random_request(rng)
            for action in ACTIONS:
                expected = _by_covers(policies, request, action)
                assert index.covers(request, action) is expected, (policies, request, action)
                checked += 1
    assert checked == 400 * 150 * len(ACTIONS)


def test_the_index_answers_as_covers_does_for_paths_written_without_the_save_check():
    policies = [("*/raw/*", "read"), ("b/a?.txt", "read"), ("b/f/", "write"), ("b//x.nii", "read"),
                ("b/f/**/*.nii", "read"), ("b/[ab]*/x", "read")]
    requests = ["b/", "b/f/", "b/a?.txt", "b/ab.txt", "c/raw/x.nii", "c/", "c/raw/", "b//x.nii", "b//",
                "b/f/x.nii", "b/f/g/h/x.nii", "b/f/g/", "b/a/x", "b/a/", "b/c/x"]
    index = PolicyIndex(policies)
    for request in requests:
        for action in ACTIONS:
            assert index.covers(request, action) is _by_covers(policies, request, action), (request, action)


def test_a_pattern_is_filed_under_the_folders_before_its_first_wildcard():
    assert head_of("b/sub-*/anat/*.nii") == "b/"
    assert head_of("b/f/**/*.nii") == "b/f/"
    assert head_of("b/f/*.nii") == "b/f/"
    assert head_of("*/raw/*") == ""


def _decides(policy_manager, resource: str, action: str = "read") -> bool:
    policy = Policy(user_uuid=USER, instance_uuid=INSTANCE, resource=resource, action=action)
    by_routes = policy_manager.validate_policy(policy)
    by_tree = action in policy_manager.get_allowed_actions(USER, INSTANCE, resource, [action])
    assert by_routes is by_tree
    return by_routes


def test_a_policy_removed_through_the_manager_stops_allowing_at_once():
    policy_manager = granted(("read", "b/f/*"))
    assert _decides(policy_manager, "b/f/x.nii")
    policy_manager.remove_policy(Policy(user_uuid=USER, instance_uuid=INSTANCE, resource="b/f/*", action="read"))
    assert not _decides(policy_manager, "b/f/x.nii")
    assert not _decides(policy_manager, "b/")


def test_a_policy_changed_through_casbin_directly_is_seen_at_the_next_check():
    policy_manager = granted(("read", "b/f/*"))
    assert _decides(policy_manager, "b/f/x.nii")
    policy_manager.enforcer.add_policy(str(USER), str(INSTANCE), "b/g/*", "read")
    assert _decides(policy_manager, "b/g/x.nii")
    policy_manager.enforcer.remove_filtered_policy(0, str(USER), str(INSTANCE), "b/f/*")
    assert not _decides(policy_manager, "b/f/x.nii")
    policy_manager.enforcer.clear_policy()
    assert not _decides(policy_manager, "b/g/x.nii")


def test_another_users_change_leaves_a_decision_as_it_was():
    policy_manager = granted(("read", "b/f/*"))
    assert _decides(policy_manager, "b/f/x.nii")
    policy_manager.enforcer.add_policy(str(uuid4()), str(INSTANCE), "b/f/x.nii", "write")
    assert _decides(policy_manager, "b/f/x.nii")
    assert not _decides(policy_manager, "b/f/x.nii", "write")


def test_checks_running_beside_changes_end_on_the_last_change():
    policy_manager = granted(("read", "b/keep/*"))
    errors = []

    def change():
        try:
            for _ in range(300):
                policy_manager.enforcer.add_policy(str(USER), str(INSTANCE), "b/f/*", "read")
                policy_manager.enforcer.remove_filtered_policy(0, str(USER), str(INSTANCE), "b/f/*")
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


def test_a_decision_stays_within_the_targets_with_ten_thousand_policies_stored():
    # AC-11 (proposed targets): one check under 1 ms, a 10,000-entry listing under 200 ms and a
    # 100,000-file folder under 1 s, for a user holding thousands of policies
    held = [("read", f"b/study/sub-{number:04d}/*") for number in range(1000)]
    held += [("read", f"b/study/sub-{number:04d}/*/*.nii") for number in range(100)]
    policy_manager = granted(*held)
    for _ in range(9 * 1000):
        policy_manager.enforcer.add_policy(str(uuid4()), str(INSTANCE), "b/study/sub-0001/*", "read")
    files = [f"b/study/sub-{number % 2000:04d}/anat/t{number}.nii" for number in range(100_000)]
    _decides(policy_manager, files[0])

    start = time.perf_counter()
    for path in files[:1000]:
        _decides(policy_manager, path)
    one_check = (time.perf_counter() - start) / 1000 / 2
    start = time.perf_counter()
    for path in files[:10_000]:
        policy_manager.get_allowed_actions(USER, INSTANCE, path, ["read"])
    listing = time.perf_counter() - start
    start = time.perf_counter()
    for path in files:
        policy_manager.get_allowed_actions(USER, INSTANCE, path, ["read"])
    folder = time.perf_counter() - start

    assert one_check < 0.001, one_check
    assert listing < 0.2, listing
    assert folder < 1.0, folder
