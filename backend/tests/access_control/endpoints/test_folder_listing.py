# backend/tests/access_control/endpoints/test_folder_listing.py
"""
A folder listing never shows what the user may not see

A user who may read one file must not learn the names of the files beside it, or of the folders
beside the ones that lead to it. The listing may be refused, or show only what the user may see:
both pass.

Calls the endpoint directly with the policy manager as the backend builds it, and mocks for the database: no database,
Keycloak or storage needed.

Verifies: AC-1
"""

import asyncio
import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:1/test")  # read at import, never used

from api.v0_1.endpoints import s3_endpoints as endpoint  # noqa: E402
from access_control.policy_check import INSTANCE, USER, granted  # noqa: E402

BUCKET = "study"
GRANT = ("read", "study/patient-7/summary.csv")

# What the bucket holds: folder path -> (subfolders, files)
TREE = {
    "/": (["/patient-7/", "/patient-8/"], ["protocol.pdf"]),
    "/patient-7/": ([], ["summary.csv", "identifiers.csv"]),
}


class MockSession:
    """Answers the endpoint's query for the folder by id."""

    def __init__(self, path):
        self.folder = SimpleNamespace(id=1, full_path=path, bucket=BUCKET)

    async def execute(self, statement):
        return SimpleNamespace(scalar_one=lambda: self.folder)


class MockTreeService:
    """What each folder holds, from TREE."""

    def __init__(self, session):
        self.path = session.folder.full_path

    async def list_children(self, bucket, folder_id):
        folders, files = TREE[self.path]
        return ([SimpleNamespace(id=i, name=path.strip("/"), full_path=path) for i, path in enumerate(folders)],
                [SimpleNamespace(id=i, name=name, key=self.path.lstrip("/") + name, size=1, last_modified=None,
                                 content_type=None) for i, name in enumerate(files)])


def listing(monkeypatch, path, grant=GRANT):
    """The folder paths and file keys a user with this grant is shown in `path`; none if refused."""
    monkeypatch.setattr(endpoint, "TreeService", MockTreeService)
    mock_user_manager = SimpleNamespace(get_user_uuid=lambda name: USER)
    mock_instance_manager = SimpleNamespace(get_instance_uuid=lambda name: INSTANCE,
                                            get_instance_by_uuid=lambda uuid: SimpleNamespace(agent=None))
    query = SimpleNamespace(instance_name="qa", bucket=BUCKET)
    try:
        shown = asyncio.run(endpoint.list_children(1, query, {"preferred_username": "alice"}, MockSession(path),
                                                   mock_user_manager, granted(grant), mock_instance_manager))
    except HTTPException as error:
        assert error.status_code == 403
        return set(), set()
    return {folder["full_path"] for folder in shown["folders"]}, {file["key"] for file in shown["files"]}


def test_a_listing_shows_no_file_the_user_may_not_read(monkeypatch):
    folders, files = listing(monkeypatch, "/patient-7/")
    assert folders == set() and files <= {"patient-7/summary.csv"}


def test_a_listing_above_a_file_shows_nothing_off_the_path_to_it(monkeypatch):
    folders, files = listing(monkeypatch, "/")
    assert folders <= {"/patient-7/"} and files == set()


@pytest.mark.xfail(strict=True, reason="listing a folder asks whether the user may act on the folder, which a policy "
                   "for the files directly in it does not allow, not whether they may browse it")
def test_a_listing_shows_the_files_a_policy_for_the_folders_files_covers(monkeypatch):
    folders, files = listing(monkeypatch, "/patient-7/", ("read", "study/patient-7/*"))
    assert folders == set() and files == {"patient-7/summary.csv", "patient-7/identifiers.csv"}
