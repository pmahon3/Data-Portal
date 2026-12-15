# backend/core/services/policies/casbin/tree_enforcer.py
"""
Casbin's enforcer, deciding each check from the user's policy tree (core/utils/policy_tree.py) and never
from model.conf's matcher.

Casbin loads, holds and saves the policies as before, so its own ways of changing them (the management
methods, load_policy, a watcher's callback) all work. Each user's policies on each storage instance are
handed out as a PolicyTree, kept beside Casbin's store and never in it. Every change to the store is noted.
A change that names its policies (add, remove, update, a removal filtered by user and instance) touches
only the trees of the users named: each reads their policies from the store again at their next check.
Any other change (a reload, a removal filtered some other way) has the stored policies grouped by user and
instance once at the next check. Either way a tree is
built again only if its user's policies differ from those it was built from.

Verifies: AC-1, AC-5, AC-6, AC-11 (docs/requirements/access-control.md)
"""

from __future__ import annotations

import threading
from collections import defaultdict

import casbin

from core.utils.policy_tree import PolicyTree

# Casbin's methods that change or reload the stored policies, besides the "_add_polic", "_remove_" and
# "_update_" ones
CHANGES = (
    "clear_policy",
    "load_policy",
    "load_filtered_policy",
    "load_increment_filtered_policy",
    "load_model",
)


# Casbin's methods that name the policies they change, with how many sets of policies each is given
NAMING = {
    "_add_policy": 1,
    "_add_policies": 1,
    "_add_policies_ex": 1,
    "_remove_policy": 1,
    "_remove_policies": 1,
    "_update_policy": 2,
    "_update_policies": 2,
}

# Casbin's removals by filter: they name a user's policies when the filter starts with a user and an instance
FILTERING = ("_remove_filtered_policy", "_remove_filtered_policy_returns_effects")

# Past this many users waiting to have their policies read again, the store is grouped once for all of
# them at the next check by one of them; past the second number, at the next check by anyone
READ_SEPARATELY = 4
WAITING_AT_MOST = 1000


class TreeEnforcer(casbin.Enforcer):
    """
    Casbin's Enforcer, with enforce() answered by the user's policy tree. Requests and policies are
    (user, storage instance, path, action). enable_enforce(False) isn't honoured: a check is always
    decided.
    """

    def __init__(self, *args, **kwargs):
        self._lock = threading.RLock()
        self._version = 0
        # (version, store list, store length, trees in use since): what a check compares before using a tree
        self._current = (-1, None, 0, {})
        # the store and its length after the last noted change, and whether it's all to be grouped again
        self._noted = (None, 0)
        self._all_changed = True
        # the users (with instance) whose policies changed since they were last read from the store
        self._users_changed = set()
        # (user, instance) -> their policies as last read from the store
        self._grouped = {}
        # (user, instance) -> (the policies their tree was built from, the tree)
        self._kept = {}
        super().__init__(*args, **kwargs)

    def _changed(self, users=None) -> None:
        """
        Note a change to the stored policies: of these (user, instance) pairs, or of anyone when none are
        given. Each tree concerned is compared with the store at its user's next check.
        """
        self._version += 1
        if users is None:
            self._all_changed = True
        else:
            self._users_changed.update(users)
            trees = self._current[3]
            for user in users:
                trees.pop(user, None)
            if len(self._users_changed) > WAITING_AT_MOST:
                self._all_changed = True
        try:
            store = self.model["p"]["p"].policy
        except (AttributeError, KeyError):
            # no model or no policies yet: the first check groups whatever is stored
            self._all_changed = True
            return
        self._noted = (store, len(store))

    def _group(self, store) -> None:
        """Group every stored policy by user and instance, and forget the users who hold none."""
        grouped = defaultdict(list)
        for row in store:
            grouped[(row[0], row[1])].append((row[2], row[3]))
        kept = {}
        for user, held in self._kept.items():
            if user in grouped:
                kept[user] = held
        self._grouped = dict(grouped)
        self._kept = kept
        self._all_changed = False
        self._users_changed = set()
        self._noted = (store, len(store))

    def user_policies(self, sub: str, dom: str) -> PolicyTree:
        """
        Return one user's stored policies on one storage instance as a tree. It's the tree they were given
        before unless their policies have changed since.

        Example: with ("alice", "qa", "b/f/*", "read") stored, user_policies("alice", "qa").decide("b/f/x", "read") -> True
        """
        key = (sub, dom)
        store = self.model["p"]["p"].policy
        version, current_store, length, trees = self._current
        if version == self._version and current_store is store and length == len(store):
            tree = trees.get(key)
            if tree is not None:
                return tree
        # Read and built under the lock every change holds: a tree is never built from a store that is
        # part-way through a change
        with self._lock:
            store = self.model["p"]["p"].policy
            trees = self._current[3]
            # A store replaced or resized other than through Casbin's methods is noticed too
            if self._all_changed or self._noted[0] is not store or self._noted[1] != len(store):
                self._group(store)
                trees = {}
            elif key in self._users_changed and len(self._users_changed) > READ_SEPARATELY:
                self._group(store)
                trees = {}
            if key in self._users_changed:
                policies = []
                for row in store:
                    if row[0] == sub and row[1] == dom:
                        policies.append((row[2], row[3]))
                if policies:
                    self._grouped[key] = policies
                else:
                    self._grouped.pop(key, None)
                    self._kept.pop(key, None)
                self._users_changed.discard(key)
            tree = trees.get(key)
            if tree is None:
                policies = self._grouped.get(key, [])
                built_from = frozenset(policies)
                held = self._kept.get(key)
                if held is not None and held[0] == built_from:
                    tree = held[1]
                else:
                    tree = PolicyTree(policies)
                    if policies:
                        self._kept[key] = (built_from, tree)
                trees[key] = tree
            self._current = (self._version, store, len(store), trees)
            return tree

    def enforce(self, *rvals) -> bool:
        """
        Decide a request (user, storage instance, path, action) from the user's policy tree.

        Example: enforce("alice", "qa", "b/f/x.nii", "read") -> True with ("alice", "qa", "b/f/*", "read") stored
        """
        if len(rvals) != 4:
            raise ValueError("A request is (user, storage instance, path, action).")
        sub, dom, obj, act = rvals
        return self.user_policies(sub, dom).decide(obj, act)

    def enforce_ex(self, *rvals) -> tuple[bool, list]:
        """Decide as enforce() does. The tree doesn't say which policy allowed a request: the list is empty."""
        return self.enforce(*rvals), []


def _users_named(name: str, args: tuple) -> set | None:
    """
    Return the (user, instance) pairs of the policies a change names, or None when it could touch anyone's.

    Example: _users_named("_add_policy", ("p", "p", ["alice", "qa", "b/f/*", "read"])) -> {("alice", "qa")}
    """
    if name in FILTERING:
        # (sec, ptype, field_index, *field_values): an empty value matches anything
        if len(args) < 5 or args[:3] != ("p", "p", 0) or args[3] == "" or args[4] == "":
            return None
        return {(args[3], args[4])}
    if name not in NAMING or len(args) != NAMING[name] + 2 or args[:2] != ("p", "p"):
        return None
    users = set()
    for rules in args[2:]:
        if not isinstance(rules, (list, tuple)):
            return None
        if name in ("_add_policy", "_remove_policy", "_update_policy"):
            rules = [rules]
        for rule in rules:
            if not isinstance(rule, (list, tuple)) or len(rule) < 2:
                return None
            users.add((rule[0], rule[1]))
    return users


def _noting_changes(method):
    """Wrap a Casbin method that changes the stored policies so the change is noted."""

    def noting(self, *args, **kwargs):
        users = None
        if not kwargs:
            users = _users_named(method.__name__, args)
        with self._lock:
            try:
                return method(self, *args, **kwargs)
            finally:
                self._changed(users)

    noting.__name__ = method.__name__
    noting.__doc__ = method.__doc__
    return noting


for _name in dir(casbin.Enforcer):
    if _name.startswith(("_add_polic", "_remove_", "_update_")) or _name in CHANGES:
        setattr(TreeEnforcer, _name, _noting_changes(getattr(casbin.Enforcer, _name)))
