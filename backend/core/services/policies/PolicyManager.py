import os
from collections import defaultdict
from uuid import UUID

from casbin import Enforcer
from casbin_pymongo_adapter import Adapter
import casbin.util

from core.db import get_mongo_database
from core.services.policies.models import Policy, Agreement
from core.utils.policy_index import Answer, PolicyIndex
from core.utils.policy_paths import covers, is_safe_request_path


class CountingEnforcer(Enforcer):
    """
    Casbin's enforcer, counting the changes to the policies it holds, so an index built from them
    knows when it's out of date. Every change goes through one of the methods counted below, whether
    the policy manager makes it or anything else holding the enforcer.
    """

    changes = 0


def _counted(method):
    """Return the enforcer method, counting a change once it has run (or failed part way)."""
    def counted(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        finally:
            self.changes += 1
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
        # from the enforcer's policies and dropped when they change: (the enforcer's change count
        # when built, the policies grouped by user and instance, the indexes built so far)
        self._indexes: tuple[int, dict, dict] = (-1, {}, {})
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

    def answer(self, policy: Policy) -> Answer:
        """
        Return how much of the requested path the policy's action reaches: ALL (everything it names),
        ITSELF (a folder held on its own, nothing in it), SOME (a folder leading to something held) or
        NONE. A path that could climb out of its folder is NONE.

        Example: write on "bucket/a/" with only "bucket/a/b/*" held for write -> SOME
        """
        if not is_safe_request_path(policy.resource):
            return Answer.NONE
        index = self._index(str(policy.user_uuid), str(policy.instance_uuid))
        return index.reach(policy.resource, policy.action).answer(policy.action)

    def _index(self, user_uuid: str, instance_uuid: str) -> PolicyIndex:
        """
        Return the index of a user's policies on a storage instance. After any change to the policies
        they are grouped again, once, and each user's index is built at their next check.
        """
        # The count is read before the policies: a change made in between is then in what's read and
        # makes the count out of date, so the next check builds again rather than missing it
        changes = self.enforcer.changes
        built_at, grouped, indexes = self._indexes
        if built_at != changes:
            grouped = defaultdict(list)
            for p_sub, p_dom, p_obj, p_act, *_ in self.enforcer.get_policy():
                grouped[p_sub, p_dom].append((p_obj, p_act))
            indexes = {}
            self._indexes = (changes, grouped, indexes)
        index = indexes.get((user_uuid, instance_uuid))
        if index is None:
            index = PolicyIndex(grouped.get((user_uuid, instance_uuid), ()))
            indexes[user_uuid, instance_uuid] = index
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
        # What model.conf's matcher decides for each action, from one walk of the index (AC-11). Asked
        # for one action, the walk skips patterns held only for others
        only = None
        if len(actions_to_check) == 1:
            only = actions_to_check[0]
        reach = self._index(str(user_uuid), str(instance_uuid)).reach(resource, only)
        allowed_actions = []
        for action in actions_to_check:
            if action not in allowed_actions and reach.answer(action) is not Answer.NONE:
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
