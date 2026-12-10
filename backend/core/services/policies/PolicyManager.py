import os
import threading
from collections import defaultdict, deque
from uuid import UUID

from casbin import Enforcer
from casbin_pymongo_adapter import Adapter
import casbin.util

from core.db import get_mongo_database
from core.services.policies.models import Policy, Agreement
from core.utils.policy_index import PolicyIndex
from core.utils.policy_paths import covers, is_safe_request_path


# How many changes the enforcer remembers the users and instances of; a check further behind groups
# every policy again
CHANGES_KEPT = 256


class CountingEnforcer(Enforcer):
    """
    Casbin's enforcer, counting the changes to the policies it holds, so an index built from them
    knows when it's out of date, and noting which users and instances each change could touch, so only
    their indexes are rebuilt. Every change goes through one of the methods counted below, whether
    the policy manager makes it or anything else holding the enforcer.
    """

    changes = 0

    def __init__(self, *args, **kwargs):
        # (the change count after each change, the (user, instance) pairs it could touch or None for
        # any), the last CHANGES_KEPT of them; set before Casbin's first load, which is a change too
        self._touched: deque = deque(maxlen=CHANGES_KEPT)
        self._touched_lock = threading.Lock()
        super().__init__(*args, **kwargs)

    def _note_change(self, touched: frozenset[tuple[str, str]] | None) -> None:
        """Count a change and note what it could touch."""
        with self._touched_lock:
            self.changes += 1
            self._touched.append((self.changes, touched))

    def touched_since(self, count: int) -> set[tuple[str, str]] | None:
        """
        Return the (user, instance) pairs the changes made after the change count was ``count`` could
        touch, or None if one of them could touch any, or they're no longer all remembered.
        """
        with self._touched_lock:
            noted = list(self._touched)
        after = [touched for number, touched in noted if number > count]
        if not noted or noted[0][0] > count + 1:
            return None
        found = set()
        for touched in after:
            if touched is None:
                return None
            found |= touched
        return found


def _rules_touched(name: str, args: tuple) -> frozenset[tuple[str, str]] | None:
    """
    Return the (user, instance) pairs a call to one of Casbin's write methods could change, from the
    policies it names, or None if it could change any: a reload, a removal by field values that don't
    name both, or rules of another kind.
    """
    if len(args) < 3 or args[:2] != ("p", "p"):
        return None
    rest = args[2:]
    if name in ("_add_policy", "_remove_policy"):
        rules = [rest[0]]
    elif name in ("_add_policies", "_add_policies_ex", "_remove_policies"):
        rules = list(rest[0])
    elif name == "_update_policy":
        rules = [rest[0], rest[1]]
    elif name == "_update_policies":
        rules = [*rest[0], *rest[1]]
    elif name == "_remove_filtered_policy" or name == "_remove_filtered_policy_returns_effects":
        # Casbin reads an empty field value as any value
        field_index, values = rest[0], rest[1:]
        if field_index != 0 or len(values) < 2 or "" in values[:2]:
            return None
        rules = [values[:2]]
    else:
        return None
    try:
        return frozenset((str(rule[0]), str(rule[1])) for rule in rules)
    except (IndexError, TypeError):
        return None


def _counted(method):
    """Return the enforcer method, counting a change once it has run (or failed part way)."""
    def counted(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        finally:
            self._note_change(_rules_touched(method.__name__, args))
    return counted


# Casbin's own writes (adding, removing and updating policies, in every form) and reloads
for _name in dir(Enforcer):
    if _name.startswith(("_add_polic", "_remove_", "_update_")) or _name in (
        "clear_policy",
        "load_filtered_policy",
        "load_increment_filtered_policy",
        "load_model",
        "load_policy",
    ):
        setattr(CountingEnforcer, _name, _counted(getattr(Enforcer, _name)))


class PolicyManager:
    """
    PolicyManager:

    Class that provides methods for managing user policies and permissions. Casbin loads and saves the
    policies (through the casbin-pymongo adapter); decisions come from an index of each user's policies
    (core/utils/policy_index.py), not from Casbin's matcher.

    Attributes:
        enforcer (CountingEnforcer): Casbin's enforcer, holding the policies and counting changes to them.
        _actions (list): A list of actions that can be performed on resources.
    """

    def __init__(self, uuids=None):
        """
        Initialise the policy manager backed by MongoDB.

        The adapter loads all existing policy rules from MongoDB on construction.
        The ``uuids`` parameter is accepted for backward compatibility but is no longer required — the adapter handles policy loading automatically.

        :param uuids: Unused; kept for backward compatibility.
        """

        # Create Casbin MongoDB adapter using an existing client
        database = get_mongo_database()
        adapter = Adapter(client=database.client, db_name=database.name)

        # Pass the adapter to the Enforcer so it owns policy persistence
        self.enforcer = CountingEnforcer(os.environ['ENFORCER_MODEL'], adapter, enable_log=False)
        # model.conf's matcher calls covers(): without it every check raises
        self.enforcer.add_function("covers", covers)
        self.enforcer.enable_auto_save(True)
        # Decisions are made from an index of each user's policies on each storage instance, built
        # from the enforcer's policies; a change drops the indexes of the users and instances it
        # touched: (the enforcer's change count when last brought up to date, the policies grouped by
        # user and instance, the indexes built so far). Brought up to date and built under the lock.
        self._indexes: tuple[int, dict, dict] = (-1, {}, {})
        self._indexes_lock = threading.Lock()
        self._actions = ['read', 'write', 'share']

    @property
    def actions(self) -> list[str]:
        return self._actions

    def get_user_policies(self, user_uuid: UUID) -> list[Policy]:
        """
        Get the user policies.

        :return: The filtered user policies.
        :rtype: list[str]
        """
        user_uuid = user_uuid.__str__()
        policies = self.enforcer.get_filtered_policy(0, user_uuid)
        result = []
        for policy in policies:
            # Unpacking order is hard-coded to match the policy definition in model.conf
            p_user_uuid, p_instance_uuid, res, act = policy
            result.append(Policy(
                user_uuid=UUID(p_user_uuid),
                instance_uuid=UUID(p_instance_uuid),
                resource=res,
                action=act
            ))
            
        return result

    def get_instance_policies(self, instance_uuid: UUID) -> list[Policy]:
        """
        Get the access point policies.

        :return: The filtered access point policies.
        :rtype: list[str]
        """
        instance_uuid = instance_uuid.__str__()

        policies = self.enforcer.get_filtered_policy(1, instance_uuid)
        result = []
        for policy in policies:
            # Unpacking order is hard-coded to match the policy definition in model.conf
            p_user_uuid, p_instance_uuid, res, act = policy
            result.append(Policy(
                user_uuid=UUID(p_user_uuid),
                instance_uuid=UUID(p_instance_uuid),
                resource=res,
                action=act
            ))

        return result

    def filter_policies(self, filter_: Policy) -> list[Policy]:
        """
        Get all policies under a user according the given filters.

        """

        def convert_to_str(value: object | None) -> str:
            return value.__str__() if value is not None else ""

        filter_ = tuple(map(convert_to_str, filter_.dict().values()))

        # Retrieve the policies matching the filter
        policies = self.enforcer.get_filtered_policy(0, *filter_)

        # Sort by access points
        result = []
        for policy in policies:
            # Unpacking order is hard-coded to match the policy definition in model.conf
            p_user_uuid, p_instance_uuid, res, act = policy
            result.append(Policy(
                user_uuid=UUID(p_user_uuid),
                instance_uuid=UUID(p_instance_uuid),
                resource=res,
                action=act
            ))

        return result

    def add_policy(self, policy: Policy) -> bool:
        """
        Adds a user policy to the system.

        :param policy: The policy to be added.
        :type policy: Policy
        """
        user_uuid = policy.user_uuid.__str__()
        instance_uuid = policy.instance_uuid.__str__()
        resource = policy.resource
        action = policy.action

        filter_ = (user_uuid, instance_uuid, resource, action)
        result = self.enforcer.add_policy(*filter_)
        if result:
            return True
        elif self.enforcer.has_policy(*filter_):
            raise ValueError("Policy already exists.")
        else:
            raise ValueError("Failed to add policy.")
        
    def add_policies(self, policies: list[Policy]) -> bool:
        """
        Add a list of policies.

        :param policies: The list of policies to be added.
        :return: True if all added successfully, False otherwise.
        """
        for policy in policies:
            if not self.add_policy(policy):
                return False
        return True

    def remove_policy(self, policy: Policy) -> bool:
        """
        Remove a policy from the enforcer.

        :param policy: The policy to be removed.
        :type policy: Policy
        """
        user_uuid = policy.user_uuid.__str__()
        instance_uid = policy.instance_uuid.__str__()
        resource = policy.resource
        action = policy.action

        filter_ = (user_uuid, instance_uid, resource, action)
        result = self.enforcer.remove_filtered_policy(0, *filter_)
        if result:
            return True
        else:
            raise ValueError("Failed to remove policy.")
        
    def remove_policies(self, policies: list[Policy]) -> bool:
        """
        Remove a list of policies.

        :param policies: The list of policies to be removed.
        :return: True if all removed successfully, False otherwise.
        """
        for policy in policies:
            if not self.remove_policy(policy):
                return False
        return True

    def remove_user_policy_store(self, user_uuid: UUID) -> bool:
        """
        Remove all policies belonging to ``user_uuid`` from MongoDB.
        """
        self.enforcer.remove_filtered_policy(0, user_uuid.__str__())
        return True

    def validate_policy(self, policy: Policy) -> bool:
        """
        Validate user access based on the provided parameters.
        """

        user_uuid = policy.user_uuid.__str__()
        instance_uuid = policy.instance_uuid.__str__()
        resource = policy.resource
        action = policy.action

        if not is_safe_request_path(resource):
            return False
        # What model.conf's matcher decides, from the index instead of every stored policy (AC-11)
        return self._index(user_uuid, instance_uuid).covers(resource, action)

    def _stored(self) -> list[list[str]]:
        """
        Return a copy of the enforcer's stored policies, taken in one step: Casbin hands out the list it
        changes in place, and a policy removed while that list is read one by one shifts the rest, so the
        reader would skip one.
        """
        return self.enforcer.get_policy().copy()

    def validate_resources(
        self,
        user_uuid: UUID | str,
        instance_uuid: UUID | str,
        resources: list[str],
        action: str,
    ) -> list[bool]:
        """
        Return validate_policy's answer for each resource, for one user, storage instance and action: the
        storage routes' check on every file a folder operation touches, with the user and instance read,
        and their index found, once for all of them rather than once per file.

        Example: (user, instance, ["b/f/a.nii", "b/g/a.nii"], "read") with only "b/f/*" held -> [True, False]
        """
        # As a Policy reads them, so the same user and instance are looked up as validate_policy's
        index = self._index(str(UUID(str(user_uuid))), str(UUID(str(instance_uuid))))
        return [is_safe_request_path(resource) and index.covers(resource, action) for resource in resources]

    def _index(self, user_uuid: str, instance_uuid: str) -> PolicyIndex:
        """
        Return the index of a user's policies on a storage instance. After a change, the policies of the
        users and instances it touched are read again, once, and their indexes built at their next check;
        after a reload, or a change that could touch anyone, every policy is grouped again.
        """
        key = (user_uuid, instance_uuid)
        built_at, grouped, indexes = self._indexes
        if built_at == self.enforcer.changes:
            index = indexes.get(key)
            if index is not None:
                return index
        with self._indexes_lock:
            # The count is read before the policies: a change made in between is then in what's read and
            # makes the count out of date, so the next check reads again rather than missing it
            changes = self.enforcer.changes
            built_at, grouped, indexes = self._indexes
            if built_at != changes:
                touched = self.enforcer.touched_since(built_at) if built_at >= 0 else None
                if touched is None:
                    grouped = defaultdict(list)
                    for p_sub, p_dom, p_obj, p_act, *_ in self._stored():
                        grouped[p_sub, p_dom].append((p_obj, p_act))
                    indexes = {}
                else:
                    users = {user for user, _ in touched}
                    found = defaultdict(list)
                    # One pass over what's stored, looking at each policy's user first
                    for row in self._stored():
                        if row[0] in users and (row[0], row[1]) in touched:
                            found[row[0], row[1]].append((row[2], row[3]))
                    for pair in touched:
                        grouped.pop(pair, None)
                        indexes.pop(pair, None)
                        if found.get(pair):
                            grouped[pair] = found[pair]
                self._indexes = (changes, grouped, indexes)
            index = indexes.get(key)
            if index is None:
                index = PolicyIndex(grouped.get(key, ()))
                indexes[key] = index
            return index

    def get_allowed_actions(
        self,
        user_uuid: UUID,
        instance_uuid: UUID,
        resource: str,
        actions_to_check: list[str] | None = None,
    ) -> list[str]:
        """
        Given this user and resource, return what actions they are allowed
        """
        if actions_to_check is None:
            actions_to_check = self._actions
            
        if not is_safe_request_path(resource):
            return []
        # What model.conf's matcher decides for each action, from the index (AC-11)
        index = self._index(str(user_uuid), str(instance_uuid))
        allowed_actions = []
        for action in actions_to_check:
            if action not in allowed_actions and index.covers(resource, action):
                allowed_actions.append(action)
        return allowed_actions

    def create_agreement(self, agreement: Agreement) -> bool:
        """
        Create an agreement.
        :param agreement: The agreement to be created.
        :type agreement: Agreement
        :return: True if successful, False otherwise.
        """
        NotImplementedError("create_agreement method is not implemented.")

    def remove_agreement(self, agreement: Agreement) -> bool:
        """
        Remove an agreement.
        :param agreement: The agreement to be removed.
        :type agreement: Agreement
        :return: True if successful, False otherwise.
        """
        NotImplementedError("remove_agreement method is not implemented.")
