# backend/tests/test_upload_creation.py
"""
A new file can be uploaded with write on its folder itself, as a folder can be created; never a replacement

Uploading a file needs write on the file's own path. Write on the folder it goes in, held on its own
(``bucket/a/``), should also allow uploading a new file directly in that folder, as it allows creating
a folder there: but only a new one. A file that's there (a finished upload, or an object in storage)
still needs write on the file to be replaced, and a file in a subfolder needs write on that subfolder.
When storage can't say whether the file is there, the upload is refused.

Calls the endpoints directly with the application's policy manager and stand-ins for the database and
storage: no database, Keycloak or storage needed.

Verifies: AC-2 (docs/requirements/access-control.md)
"""

import asyncio
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError
from fastapi import HTTPException

from test_folder_operation_checks import BUCKET, Agent, Session, setup  # noqa: F401
from test_folder_operation_checks import endpoint
from policy_check import granted

ALICE = {"preferred_username": "alice"}


def missing(resource):
    raise ClientError({"Error": {"Code": "404", "Message": "Not Found"}, "ResponseMetadata": {"HTTPStatusCode": 404}}, "HeadObject")


def forbidden(resource):
    raise ClientError({"Error": {"Code": "403", "Message": "Forbidden"}, "ResponseMetadata": {"HTTPStatusCode": 403}}, "HeadObject")


def unreachable(resource):
    raise ConnectionError("storage unreachable")


def stored(resource):
    return {"ContentLength": 3, "ETag": '"e"', "ContentType": "text/plain"}


class Storage(Agent):
    """The storage stand-in, answering HEAD as told and recording what it was asked."""

    def __init__(self, head=missing):
        super().__init__()
        self.head, self.asked = head, []

    def get_object_metadata(self, resource):
        self.asked.append(resource)
        return self.head(resource)


class Rows:
    """The file rows: the ones there (key -> status), and the ones the endpoints create or complete."""

    there: dict[str, str] = {}
    created: list[str] = []
    completed: list[int] = []

    def __init__(self, session):
        pass

    async def create_file_row(self, bucket, folder_id, name, key, content_type=None):
        if Rows.there.get(key) == "complete":
            raise ValueError
        Rows.created.append(key)
        return SimpleNamespace(id=7, key=key)

    async def create_or_replace_file_row(self, bucket, folder_id, name, key, content_type=None, replace=False):
        Rows.created.append(key)
        return SimpleNamespace(id=7, key=key)

    async def get_file(self, file_id, include_pending=False):
        key, status = next(iter(Rows.there.items()))
        return SimpleNamespace(id=file_id, bucket=BUCKET, key=key, folder_id=1, status=status, size=None, etag=None,
                               last_modified=None, content_type=None)

    async def update_from_head(self, file, head):
        Rows.completed.append(file.id)

    async def get_files_for_upload_completion(self, file_ids):
        return [SimpleNamespace(id=number, bucket=BUCKET, key=key, folder_id=1, status=status, size=None, etag=None,
                                last_modified=None, content_type=None)
                for number, (key, status) in zip(file_ids, Rows.there.items())]

    async def update_many_from_head(self, updates):
        Rows.completed += [update["id"] for update in updates]

    async def mark_files_complete_without_head(self, file_ids):
        Rows.completed += file_ids

    async def count_completed_files(self, file_ids):
        return len(Rows.completed)


class Tree:
    def __init__(self, session):
        pass

    async def build_key(self, bucket, folder_id, filename):
        folder = {1: "a", 2: "a/s"}[folder_id]
        return SimpleNamespace(id=folder_id), f"{folder}/{filename}"

    async def ensure_folder_path(self, bucket, parent_id, path):
        return SimpleNamespace(id=1)

    async def mark_folder_ancestors_complete(self, bucket, folder_id):
        pass


@pytest.fixture
def uploading(setup, monkeypatch):
    _agent, users, their_instances = setup
    storage = Storage()
    instances = SimpleNamespace(get_instance_uuid=their_instances.get_instance_uuid,
                                get_instance_by_uuid=lambda uuid: SimpleNamespace(agent=storage))
    monkeypatch.setattr(endpoint, "FileService", Rows)
    monkeypatch.setattr(endpoint, "TreeService", Tree)
    Rows.there, Rows.created, Rows.completed = {}, [], []
    return storage, users, instances


def refused(call) -> bool:
    """Run an endpoint call; return whether it was refused (403, or 409/503 for a file that's there or unknown)."""
    try:
        asyncio.run(call)
    except HTTPException as error:
        assert error.status_code in (403, 409, 503), error.status_code
        return True
    return False


def uploaded(uploading, grant, filename="x.txt", folder_id=1) -> bool:
    """Start uploading one file; return whether it started (a row and a write link), False if refused."""
    storage, users, instances = uploading
    payload = endpoint.UploadInitIn(instance_name="qa", bucket=BUCKET, folder_id=folder_id, filename=filename)
    if refused(endpoint.upload_init(payload, ALICE, Session("/a/"), users, granted(grant), instances)):
        assert Rows.created == [] and storage.write_links == []
        return False
    assert storage.write_links != []
    return True


def folder_uploaded(uploading, grant, paths, on_conflict="error", complete_rows=()) -> bool:
    """Start a folder upload into /a/; return whether it started, False if refused with nothing created."""
    storage, users, instances = uploading
    payload = endpoint.FolderUploadInitIn(instance_name="qa", bucket=BUCKET, parent_id=1, on_conflict=on_conflict,
                                          files=[{"relative_path": path} for path in paths])
    session = Session("/a/", existing_keys=list(complete_rows))
    if refused(endpoint.folder_upload_init(payload, ALICE, session, users, granted(grant), instances)):
        assert Rows.created == [] and storage.write_links == []
        return False
    assert len(storage.write_links) == len(paths)
    return True


# One file


def test_write_on_a_folder_held_on_its_own_allows_uploading_a_new_file_in_it(uploading):
    assert uploaded(uploading, ("write", "bucket/a/"))
    assert uploading[0].asked == ["bucket/a/x.txt"]


@pytest.mark.parametrize("grant", [
    ("write", "bucket/a/x.txt"),
    ("write", "bucket/a/*.txt"),
    ("write", "bucket/a/*"),
])
def test_write_on_the_file_allows_uploading_it_without_asking_storage(uploading, grant):
    assert uploaded(uploading, grant)
    assert uploading[0].asked == []


@pytest.mark.parametrize("head", [stored, forbidden, unreachable], ids=["stored", "storage refuses HEAD", "storage unreachable"])
def test_a_folder_held_on_its_own_does_not_allow_uploading_unless_storage_says_the_file_is_new(uploading, head):
    uploading[0].head = head
    assert not uploaded(uploading, ("write", "bucket/a/"))


def test_a_folder_held_on_its_own_does_not_allow_replacing_a_finished_upload(uploading):
    Rows.there = {"a/x.txt": "complete"}
    assert not uploaded(uploading, ("write", "bucket/a/"))


def test_a_folder_held_on_its_own_does_not_allow_uploading_in_a_subfolder(uploading):
    assert not uploaded(uploading, ("write", "bucket/a/"), folder_id=2)


@pytest.mark.parametrize("grant", [
    ("write", "bucket/a/b.txt"),
    ("write", "bucket/"),
    ("read", "bucket/a/"),
])
def test_write_on_something_else_does_not_allow_uploading(uploading, grant):
    assert not uploaded(uploading, grant)


@pytest.mark.parametrize("status", ["pending", "complete"], ids=["pending", "completed first by a storage event"])
def test_write_on_a_folder_held_on_its_own_allows_finishing_an_upload_in_it(uploading, status):
    storage, users, instances = uploading
    storage.head = stored
    Rows.there = {"a/x.txt": status}
    payload = endpoint.UploadCompleteIn(instance_name="qa", file_id=7)
    assert not refused(endpoint.upload_complete(payload, ALICE, Session("/a/"), users, granted(("write", "bucket/a/")), instances))
    assert Rows.completed == [7]


def test_write_on_a_folder_above_held_on_its_own_does_not_allow_finishing_an_upload(uploading):
    storage, users, instances = uploading
    Rows.there = {"a/x.txt": "pending"}
    payload = endpoint.UploadCompleteIn(instance_name="qa", file_id=7)
    assert refused(endpoint.upload_complete(payload, ALICE, Session("/a/"), users, granted(("write", "bucket/")), instances))
    assert Rows.completed == []


# A folder upload


def test_write_on_a_folder_held_on_its_own_allows_uploading_new_files_in_it_by_folder_upload(uploading):
    assert folder_uploaded(uploading, ("write", "bucket/a/"), ["x.txt", "y.txt"])
    assert sorted(uploading[0].asked) == ["bucket/a/x.txt", "bucket/a/y.txt"]


def test_a_folder_held_on_its_own_does_not_allow_a_folder_upload_reaching_a_subfolder(uploading):
    assert not folder_uploaded(uploading, ("write", "bucket/a/"), ["x.txt", "s/y.txt"])


def test_a_folder_held_on_its_own_does_not_allow_replacing_by_folder_upload(uploading):
    assert not folder_uploaded(uploading, ("write", "bucket/a/"), ["x.txt"], on_conflict="replace", complete_rows=["a/x.txt"])


@pytest.mark.parametrize("head", [stored, forbidden, unreachable], ids=["stored", "storage refuses HEAD", "storage unreachable"])
def test_a_folder_held_on_its_own_does_not_allow_a_folder_upload_unless_storage_says_each_file_is_new(uploading, head):
    uploading[0].head = head
    assert not folder_uploaded(uploading, ("write", "bucket/a/"), ["x.txt"])


def test_a_pattern_allows_a_folder_upload_into_subfolders_that_are_not_there_yet(uploading):
    # The folders the upload needs come with the files the pattern grants: a choice still to be made
    assert folder_uploaded(uploading, ("write", "bucket/a/**/*.nii"), ["s/new/x.nii"])
    assert uploading[0].asked == []


def test_write_on_a_folder_held_on_its_own_allows_finishing_a_folder_upload_in_it(uploading):
    storage, users, instances = uploading
    storage.head = stored
    Rows.there = {"a/x.txt": "pending", "a/y.txt": "complete"}
    payload = endpoint.FolderUploadCompleteIn(instance_name="qa", file_ids=[7, 8])
    result = asyncio.run(endpoint.folder_upload_complete(payload, ALICE, Session("/a/"), users,
                                                        granted(("write", "bucket/a/")), instances))
    assert result.failed == []


# Not built yet: a missing file reported as POSIX storage reports it isn't taken as missing
POSIX_MISSING = pytest.mark.xfail(strict=True, reason="a missing file reported as FileNotFoundError is taken as storage not answering")


def missing_on_posix(resource):
    raise FileNotFoundError(f"No such file: {resource}")


@POSIX_MISSING
def test_a_new_file_reported_missing_as_posix_storage_reports_it_can_be_uploaded_through_its_folder(uploading):
    uploading[0].head = missing_on_posix
    assert uploaded(uploading, ("write", "bucket/a/"))
