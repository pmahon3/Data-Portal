import os
import threading
from collections import defaultdict
from uuid import UUID

from casbin import Enforcer
from casbin_pymongo_adapter import Adapter
import casbin.util

from core.db import get_mongo_database
from core.services.policies.models import Policy, Agreement
from core.utils.policy_tree import PolicyTree, Walker
from core.utils.policy_paths import covers, is_safe_request_path


class CasbinPolicyManager:
    """
    PolicyManager:

    Class that provides methods for managing user policies and permissions. Casbin loads and saves the
    policies (through the casbin-pymongo adapter); decisions come from each user's policy tree
    (core/utils/policy_tree.py), not from Casbin's matcher.

    Attributes:
        enforcer (Enforcer): Casbin's enforcer, holding the policies. Change them through this manager's
            methods, which drop the trees a change touches; a change made on the enforcer itself isn't
            seen by a tree already built.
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
        self.enforcer = Enforcer(os.environ['ENFORCER_MODEL'], adapter, enable_log=False)
        # model.conf's matcher calls covers(): without it every check raises
        self.enforcer.add_function("covers", covers)
        self.enforcer.enable_auto_save(True)
        # Decisions are made from each user's policy tree on each storage instance, built from the
        # enforcer's policies: the policies grouped by user and instance, the trees built so far, and the
        # (user, instance) pairs changed since they were grouped (None: group every policy again).
        # Changed, read and built under the lock.
        self._grouped: dict = {}
        self._trees: dict = {}
        self._stale: set | None = None
        self._trees_lock = threading.Lock()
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
        try:
            result = self.enforcer.add_policy(*filter_)
        finally:
            self._changed((user_uuid, instance_uuid))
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
        try:
            result = self.enforcer.remove_filtered_policy(0, *filter_)
        finally:
            self._changed((user_uuid, instance_uid))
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
        try:
            self.enforcer.remove_filtered_policy(0, user_uuid.__str__())
        finally:
            # On every storage instance: every policy is grouped again
            self._changed(None)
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
        # What model.conf's matcher decides, from the policy tree instead of every stored policy (AC-11)
        return self._tree(user_uuid, instance_uuid).decide(resource, action)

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
        and their tree found, once for all of them rather than once per file.

        Example: (user, instance, ["b/f/a.nii", "b/g/a.nii"], "read") with only "b/f/*" held -> [True, False]
        """
        # As a Policy reads them, so the same user and instance are looked up as validate_policy's
        tree = self._tree(str(UUID(str(user_uuid))), str(UUID(str(instance_uuid))))
        decided = tree.decide_all(resources, action)
        return [is_safe_request_path(resource) and allowed for resource, allowed in zip(resources, decided)]

    def _changed(self, touched: tuple[str, str] | None) -> None:
        """
        Note a change to the policies of one user on one storage instance (None: of anyone), so their
        policies are read again, and their tree built, at their next check.
        """
        with self._trees_lock:
            if touched is None:
                self._stale, self._trees = None, {}
            elif self._stale is not None:
                self._stale.add(touched)
                self._trees.pop(touched, None)

    def _tree(self, user_uuid: str, instance_uuid: str) -> PolicyTree:
        """
        Return a user's policy tree on a storage instance. After a change, the policies of the users and
        instances it touched are read again, once, and their trees built at their next check; at the first
        check, or after a change that could touch anyone, every policy is grouped again.
        """
        key = (user_uuid, instance_uuid)
        tree = self._trees.get(key)
        if tree is not None:
            return tree
        # Read under the lock, which a change takes once the enforcer has it: a tree built from what was
        # read before the change is dropped by it, and one built after reads it
        with self._trees_lock:
            if self._stale is None:
                grouped = defaultdict(list)
                for p_sub, p_dom, p_obj, p_act, *_ in self._stored():
                    grouped[p_sub, p_dom].append((p_obj, p_act))
                self._grouped, self._trees, self._stale = grouped, {}, set()
            elif self._stale:
                stale, users = self._stale, {user for user, _ in self._stale}
                found = defaultdict(list)
                # One pass over what's stored, looking at each policy's user first
                for row in self._stored():
                    if row[0] in users and (row[0], row[1]) in stale:
                        found[row[0], row[1]].append((row[2], row[3]))
                for pair in stale:
                    self._grouped.pop(pair, None)
                    if found.get(pair):
                        self._grouped[pair] = found[pair]
                self._stale = set()
            tree = self._trees.get(key)
            if tree is None:
                tree = PolicyTree(self._grouped.get(key, ()))
                self._trees[key] = tree
            return tree

    def walker(self, user_uuid: UUID | str, instance_uuid: UUID | str, actions: list[str] | None = None) -> Walker:
        """
        Return get_allowed_actions() for one user and storage instance, for path after path: each
        folder's state is kept, so a path in a folder decided before costs one step (the file tree's
        listings). It answers from the policies as they are when it's made.

        Example: walker(user, instance, ["read"]).allowed_actions("b/f/x.nii") -> ["read"] with "b/f/*" held
        """
        tree = self._tree(str(UUID(str(user_uuid))), str(UUID(str(instance_uuid))))
        return Walker(tree, self._actions if actions is None else actions)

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
        # What model.conf's matcher decides for each action, from the policy tree (AC-11)
        tree = self._tree(str(user_uuid), str(instance_uuid))
        allowed_actions = []
        for action in actions_to_check:
            if action not in allowed_actions and tree.decide(resource, action):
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
