# backend/tests/access_control/policy_check.py
"""
Saving and deciding policies the way the backend does, with policies held in memory

A policy is saved through the create-policy endpoint with mock managers, so it goes through
whatever checks a new policy gets. Requests are then decided by the policy manager's own checks,
validate_policy (storage routes, in either mode) and get_allowed_actions (the file tree), which must
agree with validate_policy in "navigate" mode. The policy manager is built
by its own constructor from model.conf, with a mock of the MongoDB policy store. No database,
Keycloak or storage needed.
"""

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from casbin import persist
from fastapi import HTTPException

# Read when the endpoints are imported, never used
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:1/test")

from api.v0_1.common.models import AddPolicyRequest  # noqa: E402
from api.v0_1.endpoints import policies as endpoint  # noqa: E402
from core.services.policies.casbin.CasbinPolicyManager import CasbinPolicyManager  # noqa: E402
from core.services.policies.models import Policy  # noqa: E402

MODEL = Path(__file__).resolve().parents[2] / "core" / "services" / "policies" / "casbin" / "model.conf"
ADMIN = {"realm_access": {"roles": ["admin"]}}
USER, INSTANCE = uuid4(), uuid4()
ACTIONS = ["read", "write", "delete"]


class MockUserManager:
    def get_user_uuid(self, username):
        return USER

    def get_user(self, user_uuid):
        return {"uuid": user_uuid}


class MockInstanceManager:
    def get_instance_uuid(self, name):
        return INSTANCE

    def get_instance_by_uuid(self, instance_uuid):
        return {"uuid": instance_uuid}


class MockPolicyStore:
    def __init__(self):
        self.saved = []

    def add_policies(self, policies):
        self.saved += policies


def create(resource: str, action: str = "read") -> Policy | str:
    """Create a policy through the endpoint: the policy as saved, or the reason it was refused."""
    async def mock_init_db_roots():
        pass

    store, roots = MockPolicyStore(), endpoint.init_db_roots
    endpoint.init_db_roots = mock_init_db_roots
    try:
        request = AddPolicyRequest(username="alice", instance_name="qa", resource=resource, action=action)
        asyncio.run(endpoint.create_policy(request, ADMIN, MockUserManager(), None, store, MockInstanceManager()))
    except HTTPException as refused:
        assert refused.status_code == 400
        return str(refused.detail)
    finally:
        endpoint.init_db_roots = roots
    (policy,) = store.saved
    return policy


class MockAdapter(persist.Adapter):
    """Mocks Casbin's MongoDB adapter: nothing stored to load, nothing saved."""

    def __init__(self, **_):
        pass

    def load_policy(self, model):
        pass

    def add_policy(self, sec, ptype, rule):
        return True


def new_manager() -> CasbinPolicyManager:
    """The policy manager as the application builds it, with policies held in memory."""
    manager_module = sys.modules[CasbinPolicyManager.__module__]
    names = {"get_mongo_database": lambda: SimpleNamespace(client=None, name="test"), "Adapter": MockAdapter}
    before = {name: getattr(manager_module, name) for name in names}
    model_before = os.environ.get("ENFORCER_MODEL")
    for name, mock in names.items():
        setattr(manager_module, name, mock)
    os.environ["ENFORCER_MODEL"] = str(MODEL)
    try:
        policy_manager = CasbinPolicyManager()
    finally:
        for name, original in before.items():
            setattr(manager_module, name, original)
        if model_before is None:
            del os.environ["ENFORCER_MODEL"]
        else:
            os.environ["ENFORCER_MODEL"] = model_before
    policy_manager._actions = ACTIONS
    return policy_manager


def manager(resources: list[str], action: str = "read") -> CasbinPolicyManager:
    """The policy manager with these policies saved for USER; any the endpoint refuses aren't stored."""
    policy_manager = new_manager()
    for resource in resources:
        saved = create(resource, action)
        if isinstance(saved, Policy):
            policy_manager.enforcer.add_policy(str(saved.user_uuid), str(saved.instance_uuid), saved.resource,
                                               saved.action)
    return policy_manager


def granted(*grants: tuple[str, str]) -> CasbinPolicyManager:
    """The policy manager with (action, path) stored for USER as written, without the save check."""
    policy_manager = new_manager()
    for action, resource in grants:
        policy_manager.enforcer.add_policy(str(USER), str(INSTANCE), resource, action)
    return policy_manager


def allowed(resources: list[str], request: str, mode: str = "operate", action: str = "read",
            policy_action: str = "read") -> bool:
    """Is `action` on `request` allowed in this mode, given these policies? "operate" is acting on the
    file or folder, "navigate" showing or opening it. The file tree shows what "navigate" allows, so
    the two must give the same answer."""
    policy_manager = manager(resources, policy_action)
    policy = Policy(user_uuid=USER, instance_uuid=INSTANCE, resource=request, action=action)
    by_navigate = policy_manager.validate_policy(policy, "navigate")
    policies = policy_manager.get_request_policies(USER, INSTANCE)
    by_tree = action in policy_manager.get_allowed_actions(policies, request, [action])
    assert by_navigate is by_tree, f"navigate says {by_navigate}, the file tree says {by_tree}"
    return policy_manager.validate_policy(policy, mode)
