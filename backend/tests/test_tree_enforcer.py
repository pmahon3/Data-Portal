# backend/tests/test_tree_enforcer.py
"""
Casbin's enforcer decides from each user's policy tree: it must answer as one glob over each whole path
does whichever of Casbin's calls asks, see every change made through Casbin at the next check (its
management methods, a reload, another enforcer's change arriving through a watcher), and build again only
the trees whose policies changed.

Verifies: AC-1, AC-5, AC-11 (docs/requirements/access-control.md)
"""

import importlib
import threading

import pytest
from casbin import persist

from tests.glob_reference import decides
from tests.policy_check import MODEL

pytestmark = pytest.mark.xfail(strict=True, reason="Casbin's enforcer doesn't decide from the policy tree: the policy manager keeps the trees")

ALICE, BOB, QA = "alice", "bob", "qa"


class _Shared(persist.Adapter):
    """Stands in for MongoDB: one list of policies, loaded and saved by every enforcer given it."""

    def __init__(self):
        self.rows = []

    def load_policy(self, model):
        for row in self.rows:
            model.add_policy("p", "p", list(row))

    def add_policy(self, sec, ptype, rule):
        self.rows.append(list(rule))
        return True

    def add_policies(self, sec, ptype, rules):
        for rule in rules:
            self.rows.append(list(rule))
        return True

    def remove_policy(self, sec, ptype, rule):
        self.rows.remove(list(rule))
        return True

    def remove_policies(self, sec, ptype, rules):
        for rule in rules:
            self.rows.remove(list(rule))
        return True

    def remove_filtered_policy(self, sec, ptype, field_index, *field_values):
        kept = []
        for row in self.rows:
            if list(row[field_index:field_index + len(field_values)]) != list(field_values):
                kept.append(row)
        removed = len(kept) != len(self.rows)
        self.rows = kept
        return removed

    def update_policy(self, sec, ptype, old_rule, new_rule):
        self.rows[self.rows.index(list(old_rule))] = list(new_rule)
        return True


class _Notices:
    """Stands in for a watcher's channel: a notice from one enforcer runs every other one's callback."""

    def __init__(self):
        self.watchers = []

    def watcher(self):
        watcher = _Watcher(self)
        self.watchers.append(watcher)
        return watcher


class _Watcher:
    def __init__(self, notices):
        self.notices = notices
        self.callback = None

    def set_update_callback(self, callback):
        self.callback = callback

    def update(self):
        for other in self.notices.watchers:
            if other is not self and other.callback is not None:
                other.callback()
        return True


def _enforcer(store: _Shared, *policies: tuple[str, str, str, str]):
    """Casbin's enforcer as the policy manager makes it, over a store held in memory."""
    module = importlib.import_module("core.services.policies.casbin.tree_enforcer")
    enforcer = module.TreeEnforcer(str(MODEL), store, enable_log=False)
    enforcer.enable_auto_save(True)
    for policy in policies:
        assert enforcer.add_policy(*policy)
    return enforcer


def _watched(store: _Shared, notices: _Notices):
    """An enforcer set up with a watcher the usual way: a notice reloads the policies."""
    enforcer = _enforcer(store)
    watcher = notices.watcher()
    watcher.set_update_callback(enforcer.load_policy)
    enforcer.set_watcher(watcher)
    return enforcer


def test_a_check_is_decided_by_the_users_tree_whichever_of_casbins_calls_asks():
    held = [("b/f/*", "read"), ("b/g/**", "*"), ("b/study/sub-*/anat/*.nii", "read"), ("b/notes.txt", "write")]
    enforcer = _enforcer(_Shared(), *[(ALICE, QA, path, action) for path, action in held],
                         (BOB, QA, "b/h/*", "read"), (ALICE, "elsewhere", "b/k/*", "read"))
    paths = ["b/f/x.nii", "b/f/d/x.nii", "b/g/d/e/x", "b/study/sub-01/anat/t1.nii", "b/study/sub-01/anat/t1.json",
             "b/notes.txt", "b/h/x", "b/k/x", "b/f/", "b/study/", "b/other/", "b/f/../g/x", "b//f/x"]
    requests, expected = [], []
    for path in paths:
        for action in ("read", "write"):
            requests.append((ALICE, QA, path, action))
            expected.append(decides(held, path, action))
    assert any(expected) and not all(expected)
    assert [enforcer.enforce(*request) for request in requests] == expected
    assert [enforcer.enforce_ex(*request)[0] for request in requests] == expected
    assert enforcer.batch_enforce(requests) == expected
    assert enforcer.enforce(BOB, QA, "b/h/x", "read") and not enforcer.enforce(BOB, QA, "b/f/x.nii", "read")
    assert enforcer.enforce(ALICE, "elsewhere", "b/k/x", "read") and not enforcer.enforce(ALICE, QA, "b/k/x", "read")


def test_a_request_that_is_not_user_instance_path_and_action_is_an_error():
    enforcer = _enforcer(_Shared(), (ALICE, QA, "b/f/*", "read"))
    with pytest.raises(ValueError):
        enforcer.enforce(ALICE, "b/f/x.nii", "read")
    with pytest.raises(ValueError):
        enforcer.enforce_ex(ALICE, QA, "b/f/x.nii", "read", "extra")


def test_every_change_made_on_the_enforcer_is_seen_at_the_next_check():
    store = _Shared()
    enforcer = _enforcer(store, (ALICE, QA, "b/f/*", "read"))

    def written_to_the_store_then_reloaded():
        store.rows.append([ALICE, QA, "b/r/*", "read"])
        enforcer.load_policy()

    steps = [
        (lambda: enforcer.add_policy(ALICE, QA, "b/g/*", "read"), {"b/g/x": True, "b/f/x": True}),
        (lambda: enforcer.add_policies([[ALICE, QA, "b/h/*", "read"], [BOB, QA, "b/k/*", "read"]]),
         {"b/h/x": True, "b/k/x": False}),
        (lambda: enforcer.remove_policy(ALICE, QA, "b/g/*", "read"), {"b/g/x": False, "b/h/x": True}),
        (lambda: enforcer.remove_policies([[ALICE, QA, "b/h/*", "read"]]), {"b/h/x": False, "b/f/x": True}),
        (lambda: enforcer.update_policy([ALICE, QA, "b/f/*", "read"], [ALICE, QA, "b/m/*", "read"]),
         {"b/f/x": False, "b/m/x": True}),
        (lambda: enforcer.remove_filtered_policy(0, ALICE, QA), {"b/m/x": False}),
        (written_to_the_store_then_reloaded, {"b/r/x": True, "b/m/x": False}),
        (enforcer.clear_policy, {"b/r/x": False}),
    ]
    assert enforcer.enforce(ALICE, QA, "b/f/x", "read")
    for number, (change, expected) in enumerate(steps):
        change()
        for path, allowed in expected.items():
            assert enforcer.enforce(ALICE, QA, path, "read") is allowed, (number, path)


def test_a_change_made_on_one_enforcer_is_seen_by_another_through_a_watcher():
    store, notices = _Shared(), _Notices()
    first, second = _watched(store, notices), _watched(store, notices)
    assert first.add_policy(ALICE, QA, "b/f/*", "read")
    assert first.enforce(ALICE, QA, "b/f/x", "read") and second.enforce(ALICE, QA, "b/f/x", "read")
    # Taken away on one: refused by both
    assert second.remove_policy(ALICE, QA, "b/f/*", "read")
    assert not second.enforce(ALICE, QA, "b/f/x", "read")
    assert not first.enforce(ALICE, QA, "b/f/x", "read")


def test_a_change_or_reload_builds_again_only_the_trees_whose_policies_changed():
    store = _Shared()
    enforcer = _enforcer(store, (ALICE, QA, "b/f/*", "read"), (ALICE, QA, "b/g/*", "write"), (BOB, QA, "b/h/*", "read"))
    alice, bob = enforcer.user_policies(ALICE, QA), enforcer.user_policies(BOB, QA)
    assert enforcer.user_policies(ALICE, QA) is alice
    # A change for another user, and for this user on another instance
    enforcer.add_policy(BOB, QA, "b/k/*", "read")
    enforcer.add_policy(ALICE, "elsewhere", "b/k/*", "read")
    assert enforcer.user_policies(ALICE, QA) is alice
    changed = enforcer.user_policies(BOB, QA)
    assert changed is not bob and changed.decide("b/k/x", "read")
    # A reload that finds the same policies, in another order
    store.rows.reverse()
    enforcer.load_policy()
    assert enforcer.user_policies(ALICE, QA) is alice and enforcer.user_policies(BOB, QA) is changed
    # A reload that finds one of them changed
    store.rows.remove([ALICE, QA, "b/g/*", "write"])
    enforcer.load_policy()
    assert enforcer.user_policies(BOB, QA) is changed
    assert enforcer.user_policies(ALICE, QA) is not alice
    assert not enforcer.enforce(ALICE, QA, "b/g/x", "write") and enforcer.enforce(ALICE, QA, "b/f/x", "read")


class _Counted(list):
    """A list of stored policies that counts how often it's read from end to end."""

    reads = 0

    def __iter__(self):
        self.reads += 1
        return super().__iter__()


def test_a_change_to_one_users_policies_has_only_that_user_read_the_store_again():
    """AC-11: what a change costs the next checks mustn't grow with how many other users hold policies."""
    enforcer = _enforcer(_Shared())
    enforcer.add_policies([[ALICE, QA, "b/f/*", "read"], [BOB, QA, "b/g/*", "read"], ["carol", QA, "b/h/*", "read"]])
    store = _Counted(enforcer.model["p"]["p"].policy)
    enforcer.model["p"]["p"].policy = store
    assert enforcer.enforce(ALICE, QA, "b/f/x", "read")
    assert enforcer.enforce("carol", QA, "b/h/x", "read")

    reads = store.reads
    assert enforcer.add_policy(BOB, QA, "b/g2/*", "read")
    assert enforcer.enforce(ALICE, QA, "b/f/x", "read") and enforcer.enforce("carol", QA, "b/h/x", "read")
    assert store.reads == reads, "a check by a user whose policies didn't change read the whole store"
    assert enforcer.enforce(BOB, QA, "b/g2/x", "read") and enforcer.enforce(BOB, QA, "b/g/x", "read")
    assert store.reads == reads + 1

    assert enforcer.remove_policy(BOB, QA, "b/g/*", "read")
    assert enforcer.enforce(ALICE, QA, "b/f/x", "read") and enforcer.enforce("carol", QA, "b/h/x", "read")
    assert store.reads == reads + 1, "a check by a user whose policies didn't change read the whole store"
    assert enforcer.enforce(BOB, QA, "b/g2/x", "read") and not enforcer.enforce(BOB, QA, "b/g/x", "read")
    assert store.reads == reads + 2

    assert enforcer.update_policy([BOB, QA, "b/g2/*", "read"], ["carol", QA, "b/g2/*", "read"])
    assert not enforcer.enforce(BOB, QA, "b/g2/x", "read")
    assert enforcer.enforce("carol", QA, "b/g2/x", "read") and enforcer.enforce("carol", QA, "b/h/x", "read")


def test_a_removal_filtered_by_user_and_instance_has_only_that_user_read_the_store_again(monkeypatch):
    """The policy manager removes a policy this way. Casbin replaces its list, so the groupings are counted."""
    enforcer = _enforcer(_Shared())
    enforcer.add_policies([[ALICE, QA, "b/f/*", "read"], [BOB, QA, "b/g/*", "read"], [BOB, QA, "b/g2/*", "read"]])
    groupings = []
    group = type(enforcer)._group
    monkeypatch.setattr(type(enforcer), "_group", lambda self, store: (groupings.append(1), group(self, store))[1])
    assert enforcer.enforce(ALICE, QA, "b/f/x", "read") and enforcer.enforce(BOB, QA, "b/g/x", "read")
    assert len(groupings) == 1
    kept = enforcer.user_policies(ALICE, QA)

    assert enforcer.remove_filtered_policy(0, BOB, QA, "b/g/*", "read")
    assert enforcer.enforce(ALICE, QA, "b/f/x", "read") and enforcer.user_policies(ALICE, QA) is kept
    assert enforcer.enforce(BOB, QA, "b/g2/x", "read") and not enforcer.enforce(BOB, QA, "b/g/x", "read")
    assert len(groupings) == 1, "a removal that names its user had every user's policies grouped again"

    # a removal that doesn't name an instance could touch any of the user's trees
    assert enforcer.remove_filtered_policy(0, BOB)
    assert not enforcer.enforce(BOB, QA, "b/g2/x", "read") and enforcer.enforce(ALICE, QA, "b/f/x", "read")
    assert len(groupings) == 2 and enforcer.user_policies(ALICE, QA) is kept


def test_a_change_to_many_users_policies_at_once_is_seen_by_each_of_them():
    enforcer = _enforcer(_Shared())
    users = [f"user-{n}" for n in range(20)]
    enforcer.add_policies([[user, QA, "b/f/*", "read"] for user in users])
    for user in users:
        assert enforcer.enforce(user, QA, "b/f/x", "read")
    enforcer.add_policies([[user, QA, "b/g/*", "read"] for user in users])
    enforcer.remove_policies([[user, QA, "b/f/*", "read"] for user in users[:10]])
    for n, user in enumerate(users):
        assert enforcer.enforce(user, QA, "b/g/x", "read")
        assert enforcer.enforce(user, QA, "b/f/x", "read") == (n >= 10)


def test_checks_running_beside_reloads_and_changes_are_never_refused_what_is_held_throughout():
    store = _Shared()
    enforcer = _enforcer(store, (ALICE, QA, "b/keep/*", "read"))
    errors = []

    def reload():
        try:
            for _ in range(200):
                enforcer.load_policy()
                enforcer.add_policy(ALICE, QA, "b/f/*", "read")
                enforcer.remove_policy(ALICE, QA, "b/f/*", "read")
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    def check():
        try:
            for _ in range(3000):
                assert enforcer.enforce(ALICE, QA, "b/keep/x.nii", "read")
                enforcer.enforce(ALICE, QA, "b/f/x.nii", "read")
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    threads = [threading.Thread(target=reload), threading.Thread(target=check), threading.Thread(target=check)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert not enforcer.enforce(ALICE, QA, "b/f/x.nii", "read")
    assert enforcer.enforce(ALICE, QA, "b/keep/x.nii", "read")
