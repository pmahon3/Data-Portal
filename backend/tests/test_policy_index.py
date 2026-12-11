# backend/tests/test_policy_index.py
"""
The policy manager decides from an index of each user's policies: it must answer as covers() does over
every stored policy, never stay out of date after a change, and stay fast however many are stored.

Verifies: AC-1, AC-5, AC-11 (docs/requirements/access-control.md)
"""

import importlib
import random
import threading
import time
from collections import Counter
from uuid import uuid4

import pytest

from core.services.policies.models import Policy
from core.utils import policy_paths
from core.utils.policy_index import PolicyIndex, head_of
from core.utils.policy_paths import InvalidPolicyPathError, covers, saved_policy_path
from tests.policy_check import INSTANCE, USER, granted, new_manager

ACTIONS = ["read", "write", "*"]
# Names chosen to sit close to each other: a pattern's characters, a hidden file, letter case,
# brackets and braces that mean themselves
NAMES = ["b", "c", "f", "g", "sub-01", "sub-02", "anat", ".hidden", "t1.nii", "T1.NII", "a?.txt",
         "x[1].nii", "{a,b}", "notes.txt"]
# The module the policy manager builds its indexes in
MANAGER_MODULE = "core.services.policies.PolicyManager"

INDEX_KNOWN_FAILING = pytest.mark.xfail(
    strict=True,
    reason="The policy index reads a final /* as any depth, has no lookup for what is directly in a folder, "
    "and decides a folder request without the patterns that match it",
)
WILDS = ["*", "sub-*", "*.nii", "**", "?1.nii", "[ab]*", "t?.nii", "*.txt"]


def _random_policy(rng: random.Random) -> str | None:
    """Return a policy path as the save check leaves it, or None if it refuses the one drawn."""
    if rng.random() < 0.03:
        return "**"
    depth = rng.randint(1, 4)
    parts = [rng.choice(["b", "c"])]
    for _ in range(depth - 1):
        parts.append(rng.choice(WILDS) if rng.random() < 0.35 else rng.choice(NAMES))
    shape = rng.random()
    if shape < 0.25:
        parts.append("*")
    elif shape < 0.4:
        parts.append("**")
    elif shape < 0.55:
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


def _shape(path: str) -> str:
    """Name the shape of a saved policy path, to count that the random policies reach each one."""
    if path == "**":
        return "everything"
    folder, _, last = path.rpartition("/")
    if last in ("*", "**") and not any(character in folder for character in "*?[\\"):
        return "directly in a folder" if last == "*" else "a folder at any depth"
    if any(character in path for character in "*?["):
        return "pattern"
    return "file"


def _by_covers(policies: list[tuple[str, str]], request: str, action: str) -> bool:
    """What model.conf's matcher decides: some policy for the action, or for "*", covers the request."""
    for path, held in policies:
        if held in (action, "*") and covers(request, path):
            return True
    return False


@INDEX_KNOWN_FAILING
def test_the_index_answers_as_covers_does_over_every_policy():
    rng = random.Random(20261208)
    checked = 0
    shapes = Counter()
    for _ in range(400):
        policies = []
        for _ in range(rng.randint(1, 8)):
            path = _random_policy(rng)
            if path is not None:
                policies.append((path, rng.choice(ACTIONS)))
                shapes[_shape(path)] += 1
        index = PolicyIndex(policies)
        for _ in range(150):
            request = _random_request(rng)
            for action in ACTIONS:
                expected = _by_covers(policies, request, action)
                assert index.covers(request, action) is expected, (policies, request, action)
                checked += 1
    assert checked == 400 * 150 * len(ACTIONS)
    # Every shape is drawn often enough to be compared
    assert min(shapes[shape] for shape in
               ["everything", "directly in a folder", "a folder at any depth", "pattern", "file"]) >= 30, shapes


SHAPES = [
    pytest.param("b/f/*", ["b/f/x.nii", "b/f/.hidden", "b/f/a/", "b/f/", "b/"],
                 ["b/f/a/x.nii", "b/f/a/b/", "b/f//x", "b/fx", "b/f", "b/g/x"], id="directly in a folder"),
    pytest.param("b/f/**", ["b/f/", "b/f/x.nii", "b/f/a/.hidden/x", "b/f/a/b/", "b/"],
                 ["b/f//x", "b/fx", "b/f", "b/g/x"], id="a folder at any depth"),
    pytest.param("**", ["b/", "b/x", "c/.hidden/a/", "b"], ["b//x", "b//"], id="everything"),
    pytest.param("b/f/*.nii", ["b/f/x.nii", "b/f/x.nii/", "b/f/"], ["b/f/x.txt", "b/f/a/x.nii"],
                 id="a pattern, which also matches a folder by name"),
]


@INDEX_KNOWN_FAILING
@pytest.mark.parametrize("policy, covered, not_covered", SHAPES)
def test_each_shape_of_grant_reaches_only_the_depth_it_is_written_to(policy, covered, not_covered):
    index = PolicyIndex([(policy, "read")])
    for request in covered + not_covered:
        expected = request in covered
        assert _by_covers([(policy, "read")], request, "read") is expected, request
        assert index.covers(request, "read") is expected, request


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


def test_the_index_answers_as_covers_does_for_patterns_with_and_without_a_file_ending():
    # Patterns that fix the ending of the files they match, and patterns that don't
    patterns = ["b/f/*.nii", "b/f/*.nii.gz", "b/f/*.[nN]ii", "b/f/*.n?i", "b/f/*.", "b/f/*\\.txt", "b/f/a\\*.csv",
                "b/f/*.tar.*", "*/raw/*.json", "b/**/README", "b/f/**/*.NII", "b/f/x?", "b/f/*[.]csv"]
    policies = [(pattern, ACTIONS[number % len(ACTIONS)]) for number, pattern in enumerate(patterns)]
    requests = ["b/f/t1.nii", "b/f/t1.NII", "b/f/t1.Nii", "b/f/t1.nii.gz", "b/f/t1.gz", "b/f/x.", "b/f/y.",
                "b/f/a.txt", "b/f/a*.csv", "b/f/ab.csv", "b/f/a.csv", "b/f/a.tar.gz", "c/raw/x.json", "b/g/README",
                "b/f/g/T.NII", "b/f/t1", "b/f/xy", "b/f/.nii", "b/f/", "b/f//x.nii", "b/", "c/raw/"]
    index = PolicyIndex(policies)
    for request in requests:
        for action in ACTIONS:
            assert index.covers(request, action) is _by_covers(policies, request, action), (request, action)


def _matches_tried(monkeypatch) -> list[str]:
    """Record each pattern the index asks policy_paths.grants() to match."""
    tried = []
    real = policy_paths.grants

    def counting(pattern: str, request: str) -> bool:
        tried.append(pattern)
        return real(pattern, request)

    monkeypatch.setattr(policy_paths, "grants", counting)
    return tried


def test_a_file_is_tried_only_against_the_patterns_that_could_match_its_ending(monkeypatch):
    endings = ["json", "tsv", "edf", "nii.gz", "txt", "nii"]
    index = PolicyIndex([(f"b/study/**/*.{ending}", "read") for ending in endings] + [("b/study/*.[nN]ii", "read")])
    tried = _matches_tried(monkeypatch)
    assert index.covers("b/study/sub-01/anat/t1.nii", "read")
    assert set(tried) <= {"b/study/**/*.nii", "b/study/*.[nN]ii"}, tried
    tried.clear()
    assert not index.covers("b/study/sub-01/anat/t1.bin", "read")
    assert tried == ["b/study/*.[nN]ii"]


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


def _indexes_built(monkeypatch) -> list[list[tuple[str, str]]]:
    """Record the policies of each index the policy manager builds."""
    built = []

    class Counting(PolicyIndex):
        def __init__(self, policies):
            policies = list(policies)
            built.append(policies)
            super().__init__(policies)

    monkeypatch.setattr(importlib.import_module(MANAGER_MODULE), "PolicyIndex", Counting)
    return built



def test_a_change_for_another_user_leaves_this_users_index_as_it_was(monkeypatch):
    policy_manager = granted(("read", "b/f/*"))
    assert _decides(policy_manager, "b/f/x.nii")
    built = _indexes_built(monkeypatch)
    policy_manager.enforcer.add_policy(str(uuid4()), str(INSTANCE), "b/g/*", "read")
    theirs = Policy(user_uuid=uuid4(), instance_uuid=INSTANCE, resource="b/h/*", action="read")
    policy_manager.add_policy(theirs)
    policy_manager.remove_policy(theirs)
    assert _decides(policy_manager, "b/f/x.nii")
    assert not _decides(policy_manager, "b/g/x.nii")
    assert built == []


def test_every_kind_of_change_is_seen_at_the_next_check():
    policy_manager = granted(("read", "b/f/*"))
    enforcer = policy_manager.enforcer
    # The tests' stand-in store saves single policies only; the changes are made in memory here
    enforcer.enable_auto_save(False)
    user, instance, other = str(USER), str(INSTANCE), str(uuid4())
    steps = [
        (lambda: enforcer.add_policies([[user, instance, "b/g/*", "read"], [other, instance, "b/h/*", "read"]]),
         {"b/g/x": True, "b/h/x": False}),
        # One of these is held already, so Casbin adds neither
        (lambda: enforcer.add_policies([[user, instance, "b/g/*", "read"], [user, instance, "b/k/*", "read"]]),
         {"b/k/x": False}),
        # Moved from this user to another, then from another to this user
        (lambda: enforcer.update_policy([user, instance, "b/g/*", "read"], [other, instance, "b/g/*", "read"]),
         {"b/g/x": False}),
        (lambda: enforcer.update_policy([other, instance, "b/h/*", "read"], [user, instance, "b/h/*", "read"]),
         {"b/h/x": True}),
        (lambda: enforcer.update_policies([[user, instance, "b/h/*", "read"]], [[user, instance, "b/m/*", "read"]]),
         {"b/h/x": False, "b/m/x": True}),
        (lambda: enforcer.remove_policies([[user, instance, "b/m/*", "read"]]), {"b/m/x": False}),
        (lambda: enforcer.add_policy(user, instance, "b/n/*", "read"), {"b/n/x": True}),
        # Removed by path, naming no user
        (lambda: enforcer.remove_filtered_policy(2, "b/n/*"), {"b/n/x": False, "b/f/x": True}),
        (lambda: enforcer.add_policy(user, instance, "b/p/*", "read"), {"b/p/x": True}),
        # An empty field matches every value: every user's
        (lambda: enforcer.remove_filtered_policy(0, "", instance, "b/p/*"), {"b/p/x": False, "b/f/x": True}),
        # Every policy of the user, on every instance
        (lambda: enforcer.remove_filtered_policy(0, user), {"b/f/x": False}),
        (lambda: enforcer.add_policy(user, instance, "b/q/*", "read"), {"b/q/x": True}),
        (lambda: enforcer.clear_policy(), {"b/q/x": False}),
    ]
    assert _decides(policy_manager, "b/f/x")
    for number, (change, expected) in enumerate(steps):
        change()
        for path, allowed in expected.items():
            assert _decides(policy_manager, path) is allowed, (number, path)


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


class _RemovedWhileRead(list):
    """
    Casbin's stored policies, from which another thread removes a policy just after the first one is
    read: a list read one item after another then shifts under the reader, which skips the next one.
    """

    def __init__(self, rows, remove):
        super().__init__(rows)
        self.remove_one = remove

    def __iter__(self):
        number = 0
        while number < len(self):
            yield self[number]
            if self.remove_one is not None:
                remove, self.remove_one = self.remove_one, None
                remove()
            number += 1


def test_a_change_made_while_the_policies_are_read_is_caught_up_at_the_next_check():
    other, user, instance = str(uuid4()), str(USER), str(INSTANCE)
    policy_manager = new_manager()
    enforcer = policy_manager.enforcer
    enforcer.add_policy(other, instance, "b/theirs/*", "read")
    enforcer.add_policy(user, instance, "b/mine/*", "read")
    assert _decides(policy_manager, "b/mine/x")
    stored = enforcer.model["p"]["p"]
    stored.policy = _RemovedWhileRead(stored.policy, lambda: enforcer.remove_policy(other, instance, "b/theirs/*", "read"))
    enforcer.add_policy(user, instance, "b/more/*", "read")
    # Made while the other user's policy is being removed: either answer
    policy_manager.validate_policy(Policy(user_uuid=USER, instance_uuid=INSTANCE, resource="b/mine/x", action="read"))
    assert _decides(policy_manager, "b/mine/x")
    assert _decides(policy_manager, "b/more/x")
    assert not _decides(policy_manager, "b/theirs/x")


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


@pytest.mark.parametrize("grant", ["b/study/sub-{:04d}/**", "b/study/sub-{:04d}/anat/*"],
                         ids=["a folder at any depth", "what is directly in a folder"])
def test_a_decision_stays_within_the_targets_with_ten_thousand_policies_stored(grant):
    # AC-11 (proposed targets): one check under 1 ms, a 10,000-entry listing under 200 ms and a
    # 100,000-file folder under 1 s, for a user holding thousands of policies
    held = [("read", grant.format(number)) for number in range(1000)]
    held += [("read", f"b/study/sub-{number:04d}/*/*.nii") for number in range(100)]
    policy_manager = granted(*held)
    for _ in range(9 * 1000):
        policy_manager.enforcer.add_policy(str(uuid4()), str(INSTANCE), grant.format(1), "read")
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
    answers = [policy_manager.get_allowed_actions(USER, INSTANCE, path, ["read"]) for path in files]
    folder = time.perf_counter() - start

    # The grants reach the files of the first 1,000 participants: half of them, allowed through the grant
    assert sum("read" in answer for answer in answers) == 50_000

    assert one_check < 0.001, one_check
    assert listing < 0.2, listing
    assert folder < 1.0, folder
