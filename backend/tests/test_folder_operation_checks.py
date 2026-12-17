# backend/tests/test_folder_operation_checks.py
"""
Folder delete and folder upload act on exactly the files the user may act on

Access to one file gives no action on its folder. Access to every file an operation touches is
enough for it: the tests marked known-failing show where the endpoints, which check the folder and
not its files, refuse that.

Calls the endpoints directly with the real Casbin model and stand-ins for the database and storage:
no database, Keycloak or storage needed.

Verifies: AC-2
"""

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import casbin
import pytest
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:1/test")  # read at import, never used

from api.v0_1.endpoints import s3_endpoints as endpoint  # noqa: E402
from core.utils.policy_paths import grants, leads_to  # noqa: E402

MODEL = Path(__file__).resolve().parents[1] / "core" / "services" / "policies" / "casbin" / "model.conf"
USER, INSTANCE, BUCKET = uuid4(), uuid4(), "bucket"


class PolicyManager:
    """The real Casbin model, with the user's policies held in memory."""

    def __init__(self, *policies):
        self.enforcer = casbin.Enforcer(str(MODEL))
        self.enforcer.add_function("grants", grants)
        self.enforcer.add_function("leads_to", leads_to)
        for action, resource in policies:
            self.enforcer.add_policy(str(USER), str(INSTANCE), resource, action)

    def validate_policy(self, policy, mode="operate"):
        return self.enforcer.enforce(str(policy.user_uuid), str(policy.instance_uuid), policy.resource, policy.action,
                                     mode)


class Agent:
    s3_client = object()

    def __init__(self):
        self.deleted, self.write_links = [], []

    def delete_objects(self, resources):
        self.deleted += resources

    def generate_access_link(self, resource, action, expires):
        self.write_links.append(resource)
        return [f"https://storage/{resource}"], [resource]


class Session:
    """Answers the endpoints' queries: the folder by id, then the files it already holds."""

    def __init__(self, folder_path, existing_keys=()):
        self.folder = SimpleNamespace(id=1, full_path=folder_path, bucket=BUCKET)
        self.existing = [SimpleNamespace(key=key) for key in existing_keys]

    async def execute(self, statement):
        entity = statement.column_descriptions[0].get("entity")
        rows = [self.folder] if entity is endpoint.Folder else self.existing
        if entity is endpoint.Folder and statement.column_descriptions[0]["name"] == "full_path":
            rows = []
        return SimpleNamespace(scalar_one=lambda: rows[0], scalars=lambda: SimpleNamespace(all=lambda: rows))


class Tree:
    def __init__(self, session):
        pass

    async def delete_folder_subtree(self, bucket, folder_id):
        pass

    async def ensure_folder_path(self, bucket, parent_id, path):
        return SimpleNamespace(id=1)


class Files:
    def __init__(self, session):
        pass

    async def create_or_replace_file_row(self, *args, **kwargs):
        return SimpleNamespace(id=1)


@pytest.fixture
def agent(monkeypatch):
    monkeypatch.setattr(endpoint, "TreeService", Tree)
    monkeypatch.setattr(endpoint, "FileService", Files)
    return Agent()


def managers(agent, policy):
    """The user, policy and instance managers the endpoints are given."""
    return (SimpleNamespace(get_user_uuid=lambda name: USER), PolicyManager(policy),
            SimpleNamespace(get_instance_uuid=lambda name: INSTANCE,
                            get_instance_by_uuid=lambda uuid: SimpleNamespace(agent=agent)))


def delete(agent, monkeypatch, policy, folder, keys):
    """Delete `folder`, which holds `keys`, as a user with this one policy."""
    monkeypatch.setattr(endpoint, "list_keys_under_prefix", lambda s3, bucket, prefix: keys)
    asyncio.run(endpoint.delete_folder(1, "qa", BUCKET, {"preferred_username": "alice"}, Session(folder),
                                       *managers(agent, policy)))


def upload(agent, policy, parent, paths, existing_keys=()):
    """Upload `paths` into the folder `parent`, as a user with this one policy."""
    payload = endpoint.FolderUploadInitIn(instance_name="qa", bucket=BUCKET, parent_id=1, on_conflict="replace",
                                          files=[{"relative_path": path} for path in paths])
    asyncio.run(endpoint.folder_upload_init(payload, {"preferred_username": "alice"}, Session(parent, existing_keys),
                                            *managers(agent, policy)))


def test_delete_on_one_file_does_not_delete_its_folder(agent, monkeypatch):
    with pytest.raises(HTTPException) as refused:
        delete(agent, monkeypatch, ("delete", "bucket/del/one.nii"), "/del/", ["del/one.nii", "del/two.nii"])
    assert refused.value.status_code == 403 and agent.deleted == []


def test_write_on_one_file_does_not_allow_replacing_others_by_folder_upload(agent):
    with pytest.raises(HTTPException) as refused:
        upload(agent, ("write", "bucket/over/mine.csv"), "/over/", ["theirs.csv"], ["over/theirs.csv"])
    assert refused.value.status_code == 403 and agent.write_links == []


def test_delete_on_a_folder_deletes_everything_in_it(agent, monkeypatch):
    delete(agent, monkeypatch, ("delete", "bucket/del/**"), "/del/", ["del/one.nii", "del/two.nii"])
    assert sorted(agent.deleted) == ["bucket/del/one.nii", "bucket/del/two.nii"]


@pytest.mark.xfail(strict=True, reason="a pattern for the files in a folder also matches a subfolder by name, and "
                   "deleting that subfolder deletes everything in it")
def test_delete_on_what_is_directly_in_a_folder_does_not_delete_a_subfolder(agent, monkeypatch):
    with pytest.raises(HTTPException) as refused:
        delete(agent, monkeypatch, ("delete", "bucket/del/*"), "/del/sub/", ["del/sub/deep.nii"])
    assert refused.value.status_code == 403 and agent.deleted == []


@pytest.mark.xfail(strict=True, raises=HTTPException, reason="folder delete checks the folder, not the files in it")
def test_delete_on_every_file_in_a_folder_deletes_it(agent, monkeypatch):
    delete(agent, monkeypatch, ("delete", "bucket/del/*.nii"), "/del/", ["del/one.nii", "del/two.nii"])
    assert sorted(agent.deleted) == ["bucket/del/one.nii", "bucket/del/two.nii"]


@pytest.mark.xfail(strict=True, raises=HTTPException, reason="folder upload checks the parent folder, not the files")
def test_write_on_a_folder_allows_uploading_it_into_its_parent(agent):
    upload(agent, ("write", "bucket/lab/study/*"), "/lab/", ["study/scan.nii"])
    assert agent.write_links == ["bucket/lab/study/scan.nii"]
