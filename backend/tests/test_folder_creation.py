# backend/tests/test_folder_creation.py
"""
Creating a folder needs write on the new folder itself, as creating a file needs write on the new file

Both create endpoints check write on the parent folder and accept a parent that only leads to something
the user may write, so a write grant on one file, pattern or subfolder below lets the user create folders
anywhere beside it. Creating ``new`` in ``/a/`` should need write held on ``bucket/a/new/``: through
``bucket/a/*`` or a folder above it, or a grant on the new folder itself. Ensuring a nested path needs it
on each folder of the path.

Calls the endpoints directly with the application's policy manager and stand-ins for the database:
no database, Keycloak or storage needed.

Verifies: AC-2 (docs/requirements/access-control.md)
"""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from test_folder_operation_checks import BUCKET, Session, setup  # noqa: F401
from test_folder_operation_checks import endpoint
from policy_check import granted

ALICE = {"preferred_username": "alice"}
# The bug: the parent folder is checked, and a parent that only leads to the grant passes
ACCEPTS_A_PARENT_LEADING_TO_A_GRANT = pytest.mark.xfail(
    strict=True,
    reason="creating a folder checks write on the parent, which passes when the parent only leads to a grant below it",
)


class MakingTree:
    """Records the folders the endpoints create under /a/."""

    made: list[str] = []

    def __init__(self, session):
        pass

    async def create_folder(self, bucket, parent_id, name):
        MakingTree.made.append(name)
        return SimpleNamespace(id=2, name=name, full_path=f"/a/{name}/")

    async def ensure_folder_path(self, bucket, parent_id, relative_path):
        MakingTree.made.append(relative_path)
        name = relative_path.rstrip("/").rsplit("/", 1)[-1]
        return SimpleNamespace(id=3, name=name, full_path=f"/a/{relative_path.strip('/')}/")


@pytest.fixture
def making(setup, monkeypatch):
    monkeypatch.setattr(endpoint, "TreeService", MakingTree)
    MakingTree.made = []
    return setup


def created(making, grant: tuple[str, str]) -> bool:
    """Ask to create folder "new" in /a/; return whether it was created (False if refused with 403)."""
    _agent, users, instances = making
    payload = endpoint.CreateFolderIn(instance_name="qa", bucket=BUCKET, parent_id=1, name="new")
    call = endpoint.create_folder(payload, ALICE, Session("/a/"), users, granted(grant), instances)
    try:
        asyncio.run(call)
    except HTTPException as error:
        assert error.status_code == 403
        assert MakingTree.made == []
        return False
    assert MakingTree.made == ["new"]
    return True


def ensured(making, grant: tuple[str, str], relative_path: str = "new/deeper") -> bool:
    """Ask to ensure a nested path in /a/; return whether it was ensured (False if refused with 403)."""
    _agent, users, instances = making
    payload = endpoint.EnsureFolderPathIn(instance_name="qa", bucket=BUCKET, parent_id=1, relative_path=relative_path)
    call = endpoint.ensure_folder_path(payload, ALICE, Session("/a/"), users, granted(grant), instances)
    try:
        asyncio.run(call)
    except HTTPException as error:
        assert error.status_code == 403
        assert MakingTree.made == []
        return False
    assert MakingTree.made == [relative_path]
    return True


@pytest.mark.parametrize("grant", [
    ("write", "bucket/a/*"),
    ("write", "bucket/*"),
    ("write", "*"),
    ("*", "bucket/a/*"),
    # A grant on the new folder itself, made before it exists, as a grant on a new file allows creating it
    ("write", "bucket/a/new/*"),
])
def test_write_on_the_new_folder_allows_creating_it(making, grant):
    assert created(making, grant)


@pytest.mark.parametrize("grant", [
    pytest.param(("write", "bucket/a/b/c.txt"), marks=ACCEPTS_A_PARENT_LEADING_TO_A_GRANT),
    pytest.param(("write", "bucket/a/*.nii"), marks=ACCEPTS_A_PARENT_LEADING_TO_A_GRANT),
    pytest.param(("write", "bucket/a/b/*"), marks=ACCEPTS_A_PARENT_LEADING_TO_A_GRANT),
    pytest.param(("write", "bucket/a/new/deeper/*"), marks=ACCEPTS_A_PARENT_LEADING_TO_A_GRANT),
    ("read", "bucket/a/*"),
    ("write", "bucket/b/*"),
])
def test_write_on_something_else_in_the_folder_does_not_allow_creating_a_folder(making, grant):
    assert not created(making, grant)


@pytest.mark.parametrize("grant", [
    ("write", "bucket/a/*"),
    ("write", "*"),
    ("write", "bucket/a/new/*"),
])
def test_write_on_every_folder_of_a_path_allows_ensuring_it(making, grant):
    assert ensured(making, grant)


@pytest.mark.parametrize("grant", [
    pytest.param(("write", "bucket/a/b/c.txt"), marks=ACCEPTS_A_PARENT_LEADING_TO_A_GRANT),
    pytest.param(("write", "bucket/a/*.nii"), marks=ACCEPTS_A_PARENT_LEADING_TO_A_GRANT),
    # Holds the deepest folder but not "new", which ensuring the path may create
    pytest.param(("write", "bucket/a/new/deeper/*"), marks=ACCEPTS_A_PARENT_LEADING_TO_A_GRANT),
    ("read", "bucket/a/*"),
])
def test_write_on_only_part_of_a_path_does_not_allow_ensuring_it(making, grant):
    assert not ensured(making, grant)
