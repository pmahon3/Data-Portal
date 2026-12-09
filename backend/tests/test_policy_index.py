# backend/tests/test_policy_index.py
"""
The policy manager decides from an index of each user's policies: its walk must answer ALL exactly when
some policy grants everything the request names (the file, or a folder and all in it), ALL or ITSELF
exactly when some policy grants() it, and anything but NONE exactly when some policy covers() it; never
stay out of date after a change, and stay fast however many are stored.

Verifies: AC-1, AC-5, AC-11 (docs/requirements/access-control.md)
"""

import random
import threading
import time
from uuid import uuid4

import pytest

from core.services.policies.models import Policy
from core.utils.policy_index import Answer, PolicyIndex, head_of
from core.utils.policy_paths import InvalidPolicyPathError, covers, grants, is_pattern, saved_policy_path
from tests.policy_check import INSTANCE, USER, granted

ACTIONS = ["read", "write", "*"]
# Not built yet: the walk counts a folder held on its own as held with all in it
FOLDER_ON_ITS_OWN = pytest.mark.xfail(strict=True, reason="the walk counts a folder held on its own as held with everything in it")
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
    elif shape < 0.62:
        # A folder on its own
        parts.append("")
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


def _by_grants(policies: list[tuple[str, str]], request: str, action: str) -> bool:
    """Whether some policy for the action, or for "*", grants the requested path itself."""
    for path, held in policies:
        if held in (action, "*") and grants(path, request):
            return True
    return False


def _by_everything(policies: list[tuple[str, str]], request: str, action: str) -> bool:
    """Whether some policy grants everything the request names: the file, or the folder and all in it."""
    if not request.endswith("/"):
        return _by_grants(policies, request, action)
    for path, held in policies:
        if held not in (action, "*"):
            continue
        if path == "*" or (path.endswith("/*") and not is_pattern(path) and request.startswith(path[:-1])):
            return True
    return False


def _expected(policies: list[tuple[str, str]], request: str, action: str) -> Answer:
    """
    ALL where some policy grants everything the request names, ITSELF where one grants only the folder
    itself, SOME where one only covers it, NONE otherwise.
    """
    if _by_everything(policies, request, action):
        return Answer.ALL
    if _by_grants(policies, request, action):
        return Answer.ITSELF
    if _by_covers(policies, request, action):
        return Answer.SOME
    return Answer.NONE


def _assert_answers(index: PolicyIndex, policies: list[tuple[str, str]], request: str, action: str) -> None:
    """The walk for every action, the walk for one, and both wrappers each answer as the policies do."""
    expected = _expected(policies, request, action)
    case = (policies, request, action)
    assert index.reach(request).answer(action) is expected, case
    assert index.reach(request, action).answer(action) is expected, case
    assert index.grants(request, action) is (expected in (Answer.ALL, Answer.ITSELF)), case
    assert index.covers(request, action) is (expected is not Answer.NONE), case


@FOLDER_ON_ITS_OWN
def test_the_walk_answers_all_where_a_policy_grants_and_some_where_one_only_covers():
    rng = random.Random(20261208)
    answers = {answer: 0 for answer in Answer}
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
                _assert_answers(index, policies, request, action)
                answers[_expected(policies, request, action)] += 1
    assert sum(answers.values()) == 400 * 150 * len(ACTIONS)
    # Each answer is drawn often enough to count
    assert min(answers.values()) > 1_000, answers


def test_a_file_is_reached_entirely_or_not_at_all():
    index = PolicyIndex([("b/f/*", "read"), ("b/g/*.nii", "write"), ("b/h/x.nii", "delete"), ("b/sub-*/a/*", "read")])
    for request in ["b/f/x.nii", "b/g/x.nii", "b/g/x.txt", "b/h/x.nii", "b/h/y.nii", "b/sub-01/a/x", "b/x"]:
        reach = index.reach(request)
        assert reach.some == frozenset(), request


@FOLDER_ON_ITS_OWN
def test_a_folder_on_its_own_is_held_itself_and_nothing_below_it():
    index = PolicyIndex([("b/a/", "write")])
    assert index.reach("b/a/").answer("write") is Answer.ITSELF
    assert index.reach("b/").answer("write") is Answer.SOME
    for request in ["b/a/x.txt", "b/a/sub/", "b/a/sub/x.txt", "b/b/"]:
        assert index.reach(request).answer("write") is Answer.NONE, request
    assert index.grants("b/a/", "write") and not index.grants("b/a/x.txt", "write")


def test_a_pattern_held_for_two_actions_is_tried_until_both_are_found():
    # Read is already held through the folder when the pattern is reached; write comes only from it
    policies = [("b/*", "read"), ("b/*/y.nii", "read"), ("b/*/y.nii", "write")]
    index = PolicyIndex(policies)
    assert index.reach("b/h/y.nii").answer("write") is Answer.ALL
    assert index.reach("b/h/").answer("write") is Answer.SOME
    assert index.reach("b/h/x.nii").answer("write") is Answer.NONE


@FOLDER_ON_ITS_OWN
def test_the_walk_answers_as_the_policies_do_for_paths_written_without_the_save_check():
    # Each of these is refused by the save check, but one stored another way must still be decided as
    # covers() and grants() decide it: a pattern with no literal head, a pattern and a folder with an empty
    # part
    policies = [("*/raw/*", "read"), ("b/a?.txt", "read"), ("b//x.nii", "read"),
                ("b/f/**/*.nii", "read"), ("b/[ab]*/x", "read"), ("b//g/*.nii", "write"), ("c//*", "delete")]
    requests = ["b/", "b/f/", "b/a?.txt", "b/ab.txt", "c/raw/x.nii", "c/", "c/raw/", "b//x.nii", "b//",
                "b/f/x.nii", "b/f/g/h/x.nii", "b/f/g/", "b/a/x", "b/a/", "b/c/x", "b//g/", "b//g/x.nii",
                "c//", "c//x", "c//d/", "b/f", ""]
    index = PolicyIndex(policies)
    for request in requests:
        for action in ACTIONS + ["delete"]:
            _assert_answers(index, policies, request, action)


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
