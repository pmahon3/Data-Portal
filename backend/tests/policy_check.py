# backend/tests/policy_check.py
"""
Saving and deciding policies the way the backend does, with policies held in memory

A policy is saved through the create-policy endpoint with stand-in managers, so it goes through
whatever checks a new policy gets. Requests are then decided by the policy manager's own checks:
validate_policy (storage routes) and get_allowed_actions (the file tree), on an enforcer built from
model.conf. No database, Keycloak or storage needed.
"""

import asyncio
import os
from pathlib import Path
from uuid import uuid4

import casbin
from fastapi import HTTPException

# Read when the endpoints are imported, never used
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:1/test")

from api.v0_1.common.models import AddPolicyRequest  # noqa: E402
from api.v0_1.endpoints import policies as endpoint  # noqa: E402
from core.services.policies.casbin.CasbinPolicyManager import CasbinPolicyManager  # noqa: E402
from core.services.policies.models import Policy  # noqa: E402

MODEL = Path(__file__).resolve().parents[1] / "core" / "services" / "policies" / "casbin" / "model.conf"
ADMIN = {"realm_access": {"roles": ["admin"]}}
USER, INSTANCE = uuid4(), uuid4()
ACTIONS = ["read", "write", "delete"]


class _Users:
    def get_user_uuid(self, username):
        return USER

    def get_user(self, user_uuid):
        return {"uuid": user_uuid}


class _Instances:
    def get_instance_uuid(self, name):
        return INSTANCE

    def get_instance_by_uuid(self, instance_uuid):
        return {"uuid": instance_uuid}


class _Store:
    def __init__(self):
        self.saved = []

    def add_policies(self, policies):
        self.saved += policies


def create(resource: str, action: str = "read") -> Policy | str:
    """Create a policy through the endpoint: the policy as saved, or the reason it was refused."""
    async def no_roots():
        pass

    store, roots = _Store(), endpoint.init_db_roots
    endpoint.init_db_roots = no_roots
    try:
        request = AddPolicyRequest(username="alice", instance_name="qa", resource=resource, action=action)
        asyncio.run(endpoint.create_policy(request, ADMIN, _Users(), None, store, _Instances()))
    except HTTPException as refused:
        assert refused.status_code == 400
        return str(refused.detail)
    finally:
        endpoint.init_db_roots = roots
    (policy,) = store.saved
    return policy


def manager(resources: list[str], action: str = "read") -> CasbinPolicyManager:
    """The policy manager with these policies saved for USER; any the endpoint refuses aren't stored."""
    policy_manager = CasbinPolicyManager.__new__(CasbinPolicyManager)
    policy_manager.enforcer = casbin.Enforcer(str(MODEL))
    policy_manager._actions = ACTIONS
    for resource in resources:
        saved = create(resource, action)
        if isinstance(saved, Policy):
            policy_manager.enforcer.add_policy(str(saved.user_uuid), str(saved.instance_uuid), saved.resource,
                                               saved.action)
    return policy_manager


def allowed(resources: list[str], request: str, action: str = "read", policy_action: str = "read") -> bool:
    """Is `action` on `request` allowed by the storage routes' check, given these policies?"""
    policy = Policy(user_uuid=USER, instance_uuid=INSTANCE, resource=request, action=action)
    return manager(resources, policy_action).validate_policy(policy)


def tree_allowed(resources: list[str], request: str, action: str = "read", policy_action: str = "read") -> bool:
    """Is `action` on `request` allowed by the file tree's check, given these policies?"""
    return action in manager(resources, policy_action).get_allowed_actions(USER, INSTANCE, request, [action])
