# backend/tests/test_folder_operation_checks.py
"""
Folder delete and folder upload act only on files the user may act on

Both endpoints check the user's permission once, on the folder, and then act on every file in it.
A user allowed to delete one file can delete its whole folder; a user allowed to write one file can
replace the others with a folder upload. Each request should be refused, or act only on files the
user could delete or write one by one.

A permission reaches only the depth it is written to: write on "bucket/f/*" allows creating a file or a
folder directly in f, and nothing inside a subfolder of f; "bucket/f/**" reaches any depth.

Calls the endpoints directly with the application's enforcer and stand-ins for the database and storage:
no database, Keycloak or storage needed.

Verifies: AC-5, AC-2
"""

import asyncio
import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:1/test")  # read at import, never used

from api.v0_1.endpoints import s3_endpoints as endpoint
from policy_check import INSTANCE, USER, granted

BUCKET = "bucket"

# What the routes do today: they check the folder a new folder goes in, and a final /* reaches any depth
ONE_LEVEL = pytest.mark.xfail(strict=True, reason="a final /* reaches every depth below the folder")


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
        return SimpleNamespace(id=1, name=path.rsplit("/", 1)[-1], full_path=path)

    async def create_folder(self, bucket, parent_id, name):
        return SimpleNamespace(id=2, name=name, full_path=name)


class Files:
    def __init__(self, session):
        pass

    async def create_or_replace_file_row(self, *args, **kwargs):
        return SimpleNamespace(id=1)


@pytest.fixture
def setup(monkeypatch):
    agent = Agent()
    monkeypatch.setattr(endpoint, "TreeService", Tree)
    monkeypatch.setattr(endpoint, "FileService", Files)
    users = SimpleNamespace(get_user_uuid=lambda name: USER)
    instances = SimpleNamespace(get_instance_uuid=lambda name: INSTANCE,
                                get_instance_by_uuid=lambda uuid: SimpleNamespace(agent=agent))
    return agent, users, instances


def refused(call) -> bool:
    try:
        asyncio.run(call)
    except HTTPException as error:
        assert error.status_code == 403
        return True
    return False


def test_delete_on_one_file_does_not_delete_its_folder(setup, monkeypatch):
    agent, users, instances = setup
    monkeypatch.setattr(endpoint, "list_keys_under_prefix", lambda s3, bucket, prefix: ["del/one.nii", "del/two.nii"])
    policies = granted(("delete", "bucket/del/one.nii"))
    call = endpoint.delete_folder(1, "qa", BUCKET, {"preferred_username": "alice"}, Session("/del/"), users, policies, instances)
    assert refused(call) or agent.deleted == ["bucket/del/one.nii"]
    assert "bucket/del/two.nii" not in agent.deleted


def test_write_on_one_file_does_not_allow_replacing_others_by_folder_upload(setup):
    agent, users, instances = setup
    policies = granted(("write", "bucket/over/mine.csv"))
    payload = endpoint.FolderUploadInitIn(instance_name="qa", bucket=BUCKET, parent_id=1, on_conflict="replace",
                                          files=[{"relative_path": "theirs.csv"}, {"relative_path": "sub/other.csv"}])
    session = Session("/over/", existing_keys=["over/theirs.csv", "over/sub/other.csv"])
    call = endpoint.folder_upload_init(payload, {"preferred_username": "alice"}, session, users, policies, instances)
    assert refused(call) or agent.write_links == []


def test_delete_on_a_folder_deletes_everything_in_it(setup, monkeypatch):
    """Already true today, and must stay true."""
    agent, users, instances = setup
    monkeypatch.setattr(endpoint, "list_keys_under_prefix", lambda s3, bucket, prefix: ["del/one.nii", "del/two.nii"])
    policies = granted(("delete", "bucket/del/*"))
    asyncio.run(endpoint.delete_folder(1, "qa", BUCKET, {"preferred_username": "alice"}, Session("/del/"), users, policies, instances))
    assert sorted(agent.deleted) == ["bucket/del/one.nii", "bucket/del/two.nii"]


def test_write_on_a_folder_at_any_depth_allows_replacing_its_files_by_folder_upload(setup):
    agent, users, instances = setup
    policies = granted(("write", "bucket/over/**"))
    payload = endpoint.FolderUploadInitIn(instance_name="qa", bucket=BUCKET, parent_id=1, on_conflict="replace",
                                          files=[{"relative_path": "theirs.csv"}, {"relative_path": "sub/other.csv"}])
    session = Session("/over/", existing_keys=["over/theirs.csv", "over/sub/other.csv"])
    asyncio.run(endpoint.folder_upload_init(payload, {"preferred_username": "alice"}, session, users, policies, instances))
    assert sorted(agent.write_links) == ["bucket/over/sub/other.csv", "bucket/over/theirs.csv"]

@pytest.mark.xfail(strict=True, reason="a final /* reaches every depth below the folder")
def test_write_on_what_is_directly_in_a_folder_does_not_reach_its_subfolders_by_folder_upload(setup):
    agent, users, instances = setup
    policies = granted(("write", "bucket/over/*"))
    payload = endpoint.FolderUploadInitIn(instance_name="qa", bucket=BUCKET, parent_id=1, on_conflict="replace",
                                          files=[{"relative_path": "theirs.csv"}, {"relative_path": "sub/other.csv"}])
    session = Session("/over/", existing_keys=["over/theirs.csv", "over/sub/other.csv"])
    call = endpoint.folder_upload_init(payload, {"preferred_username": "alice"}, session, users, policies, instances)
    assert refused(call) or "bucket/over/sub/other.csv" not in agent.write_links


CREATED = [
    pytest.param("/f/", "new", True, id="directly in the folder"),
    pytest.param("/f/a/", "new", False, id="inside a subfolder", marks=ONE_LEVEL),
]


@pytest.mark.parametrize("parent, name, allowed", CREATED)
def test_write_on_what_is_directly_in_a_folder_creates_a_folder_there_and_no_deeper(setup, parent, name, allowed):
    _agent, users, instances = setup
    policies = granted(("write", "bucket/f/*"))
    payload = endpoint.CreateFolderIn(instance_name="qa", bucket=BUCKET, parent_id=1, name=name)
    call = endpoint.create_folder(payload, {"preferred_username": "alice"}, Session(parent), users, policies, instances)
    assert refused(call) is not allowed


ENSURED = [
    pytest.param("new", True, id="one folder directly in it"),
    pytest.param("new/deeper", False, id="a folder inside that one", marks=ONE_LEVEL),
]


@pytest.mark.parametrize("relative_path, allowed", ENSURED)
def test_write_on_what_is_directly_in_a_folder_ensures_a_path_one_level_deep(setup, relative_path, allowed):
    _agent, users, instances = setup
    policies = granted(("write", "bucket/f/*"))
    payload = endpoint.EnsureFolderPathIn(instance_name="qa", bucket=BUCKET, parent_id=1, relative_path=relative_path)
    call = endpoint.ensure_folder_path(payload, {"preferred_username": "alice"}, Session("/f/"), users, policies,
                                       instances)
    assert refused(call) is not allowed


@pytest.mark.xfail(strict=True, reason="a folder under a final ** is granted only where it leads to a file")
def test_write_on_a_folder_at_any_depth_creates_folders_at_any_depth(setup):
    _agent, users, instances = setup
    policies = granted(("write", "bucket/f/**"))
    payload = endpoint.EnsureFolderPathIn(instance_name="qa", bucket=BUCKET, parent_id=1, relative_path="a/b/c")
    call = endpoint.ensure_folder_path(payload, {"preferred_username": "alice"}, Session("/f/a/"), users, policies,
                                       instances)
    assert not refused(call)

# A pattern grant covers part of a folder: the files whose names it matches


def test_delete_on_an_ending_does_not_delete_other_files_in_the_folder(setup, monkeypatch):
    agent, users, instances = setup
    monkeypatch.setattr(endpoint, "list_keys_under_prefix", lambda s3, bucket, prefix: ["del/one.nii", "del/notes.txt"])
    policies = granted(("delete", "bucket/del/*.nii"))
    call = endpoint.delete_folder(1, "qa", BUCKET, {"preferred_username": "alice"}, Session("/del/"), users, policies, instances)
    assert refused(call) or agent.deleted == ["bucket/del/one.nii"]
    assert "bucket/del/notes.txt" not in agent.deleted


def test_write_on_an_ending_does_not_allow_replacing_other_files_by_folder_upload(setup):
    agent, users, instances = setup
    policies = granted(("write", "bucket/over/*.nii"))
    payload = endpoint.FolderUploadInitIn(instance_name="qa", bucket=BUCKET, parent_id=1, on_conflict="replace",
                                          files=[{"relative_path": "scan.nii"}, {"relative_path": "theirs.csv"}])
    session = Session("/over/", existing_keys=["over/scan.nii", "over/theirs.csv"])
    call = endpoint.folder_upload_init(payload, {"preferred_username": "alice"}, session, users, policies, instances)
    assert refused(call) or "bucket/over/theirs.csv" not in agent.write_links
