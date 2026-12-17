"""Full and lazy trees reuse only the current user and instance's policies."""

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import casbin
import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:1/test")

from api.v0_1.endpoints import file_tree_db as tree  # noqa: E402
from core.services.policies.casbin.CasbinPolicyManager import CasbinPolicyManager  # noqa: E402


def rows(*items):
    result = Mock()
    result.scalars.return_value.all.return_value = items
    return result


@pytest.mark.parametrize("view", ["full", "roots", "children"])
def test_filter_once_per_tree_request(view, monkeypatch):
    user, instance = uuid4(), uuid4()
    manager = CasbinPolicyManager.__new__(CasbinPolicyManager)
    model = Path(__file__).resolve().parents[1] / "core/services/policies/casbin/model.conf"
    enforcer = manager.enforcer = casbin.Enforcer(str(model))
    enforcer.add_policy(str(user), str(instance), "bucket/data/visible", "read")
    enforcer.add_policy(str(user), str(instance), "bucket/visible", "read")
    enforcer.add_policy(str(uuid4()), str(instance), "bucket/hidden", "read")
    enforcer.add_policy(str(user), str(uuid4()), "other/**", "read")
    enforcer.get_filtered_policy = Mock(wraps=enforcer.get_filtered_policy)

    root = SimpleNamespace(id=1, bucket="bucket", full_path="/")
    other = SimpleNamespace(id=2, bucket="other", full_path="/")
    folder = SimpleNamespace(id=3, bucket="bucket", full_path="/data/", name="data", parent_id=1)
    files = [SimpleNamespace(id=i, bucket="bucket", folder_id=1, key=name, name=name)
             for i, name in enumerate(["visible", "hidden"])]
    monkeypatch.setattr(tree, "has_folder_children", AsyncMock(return_value=True))
    agent = SimpleNamespace(fetch_all_buckets=lambda: ["bucket", "other"])
    kwargs = dict(
        instance_uuid=str(instance), access="read", token_payload={"preferred_username": "alice"},
        user_manager=SimpleNamespace(get_user_uuid=lambda name: user),
        instance_manager=SimpleNamespace(get_instance_by_uuid=lambda uid: SimpleNamespace(agent=agent)),
        policy_manager=manager,
    )
    if view == "full":
        endpoint = tree.dashboard_db
        results = [rows(root, other), rows(folder), rows(*files)]
        expected = ["bucket", "data", "visible"]
    elif view == "roots":
        endpoint = tree.dashboard_children_db
        kwargs["parent_id"] = None
        results = [rows(root, other)]
        expected = ["bucket"]
    else:
        endpoint = tree.dashboard_children_db
        kwargs["parent_id"] = root.id
        results = [SimpleNamespace(scalar_one_or_none=lambda: root), rows(folder), rows(*files)]
        expected = ["data", "visible"]

    session = SimpleNamespace(execute=AsyncMock(side_effect=results))
    response = asyncio.run(endpoint(session=session, **kwargs))
    assert [node["text"] for node in json.loads(response.body)["assets"]] == expected
    enforcer.get_filtered_policy.assert_called_once_with(0, str(user), str(instance))
