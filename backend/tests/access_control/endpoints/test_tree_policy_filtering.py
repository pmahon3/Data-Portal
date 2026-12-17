"""
Full and lazy trees reuse only the current user and instance's policies

Calls the endpoints directly with the policy manager as the backend builds it, and mocks for the database.
"""

import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:1/test")

from api.v0_1.endpoints import file_tree_db as tree  # noqa: E402
from access_control.policy_check import INSTANCE, USER, new_manager  # noqa: E402


def mock_rows(*items):
    result = Mock()
    result.scalars.return_value.all.return_value = items
    return result


@pytest.mark.parametrize("view", ["full", "roots", "children"])
def test_filter_once_per_tree_request(view, monkeypatch):
    user, instance = USER, INSTANCE
    policy_manager = new_manager()
    enforcer = policy_manager.enforcer
    enforcer.add_policy(str(user), str(instance), "bucket/data/visible", "read")
    enforcer.add_policy(str(user), str(instance), "bucket/visible", "read")
    enforcer.add_policy(str(uuid4()), str(instance), "bucket/hidden", "read")
    enforcer.add_policy(str(user), str(uuid4()), "other/**", "read")
    enforcer.get_filtered_policy = Mock(wraps=enforcer.get_filtered_policy)

    mock_root = SimpleNamespace(id=1, bucket="bucket", full_path="/")
    mock_other = SimpleNamespace(id=2, bucket="other", full_path="/")
    mock_folder = SimpleNamespace(id=3, bucket="bucket", full_path="/data/", name="data", parent_id=1)
    mock_files = [SimpleNamespace(id=i, bucket="bucket", folder_id=1, key=name, name=name)
             for i, name in enumerate(["visible", "hidden"])]
    monkeypatch.setattr(tree, "has_folder_children", AsyncMock(return_value=True))
    mock_agent = SimpleNamespace(fetch_all_buckets=lambda: ["bucket", "other"])
    mock_user_manager = SimpleNamespace(get_user_uuid=lambda name: user)
    mock_instance_manager = SimpleNamespace(get_instance_by_uuid=lambda uid: SimpleNamespace(agent=mock_agent))
    kwargs = dict(
        instance_uuid=str(instance), access="read", token_payload={"preferred_username": "alice"},
        user_manager=mock_user_manager,
        instance_manager=mock_instance_manager,
        policy_manager=policy_manager,
    )
    if view == "full":
        endpoint = tree.dashboard_db
        results = [mock_rows(mock_root, mock_other), mock_rows(mock_folder), mock_rows(*mock_files)]
        expected = ["bucket", "data", "visible"]
    elif view == "roots":
        endpoint = tree.dashboard_children_db
        kwargs["parent_id"] = None
        results = [mock_rows(mock_root, mock_other)]
        expected = ["bucket"]
    else:
        endpoint = tree.dashboard_children_db
        kwargs["parent_id"] = mock_root.id
        results = [SimpleNamespace(scalar_one_or_none=lambda: mock_root), mock_rows(mock_folder), mock_rows(*mock_files)]
        expected = ["data", "visible"]

    mock_session = SimpleNamespace(execute=AsyncMock(side_effect=results))
    response = asyncio.run(endpoint(session=mock_session, **kwargs))
    assert [node["text"] for node in json.loads(response.body)["assets"]] == expected
    enforcer.get_filtered_policy.assert_called_once_with(0, str(user), str(instance))
