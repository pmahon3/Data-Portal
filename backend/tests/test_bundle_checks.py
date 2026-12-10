# backend/tests/test_bundle_checks.py
"""
A download bundle holds only files the user may read: a requested file they can't read refuses the
bundle, and one they can is bundled.

Calls the endpoint directly with the application's policy manager and stand-ins for the database and
storage: no database, Keycloak or storage needed.

Verifies: AC-1 (docs/requirements/access-control.md)
"""

import asyncio
import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:1/test")  # read at import, never used

from api.v0_1.endpoints import s3_endpoints as endpoint
from policy_check import INSTANCE, USER, granted

FILES = {1: SimpleNamespace(id=1, bucket="b", key="f/a.nii"), 2: SimpleNamespace(id=2, bucket="b", key="g/a.nii")}


class Files:
    def __init__(self, session):
        pass

    async def get_files(self, ids):
        return [FILES[number] for number in ids if number in FILES]


class Agent:
    def generate_access_link(self, resource, action, expires):
        return [f"https://storage/{resource}"], None


@pytest.fixture
def bundle(monkeypatch):
    monkeypatch.setattr(endpoint, "FileService", Files)
    monkeypatch.setattr(endpoint, "get_instance_agent", lambda manager, name: (INSTANCE, Agent()))
    users = SimpleNamespace(get_user_uuid=lambda name: USER)
    policy_manager = granted(("read", "b/f/*"))

    def request(file_ids):
        body = endpoint.BundleCreateRequest(instance_name="instance", file_ids=file_ids, folder_ids=[])
        return asyncio.run(endpoint.create_asset_bundle(body, {"preferred_username": "user"}, None, users,
                                                        policy_manager, None))
    return request


def test_a_file_the_user_can_read_is_bundled(bundle):
    assert bundle([1]).single_file_url == "https://storage/b/f/a.nii"


def test_a_requested_file_the_user_cannot_read_refuses_the_bundle(bundle):
    with pytest.raises(HTTPException) as refused:
        bundle([1, 2])
    assert refused.value.status_code == 403
