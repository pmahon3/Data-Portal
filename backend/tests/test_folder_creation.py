# backend/tests/test_folder_creation.py
"""
Creating a folder needs write on the folder it's created in, or on the new folder itself, as for a file

Both create endpoints check write on the parent folder and accept a parent that only leads to something
the user may write, so a write grant on one file, pattern or subfolder below lets the user create folders
anywhere beside it. Creating ``new`` in ``/a/`` should need write held on ``/a/`` itself (``bucket/a/``,
``bucket/a/*`` or a folder above it) or on ``bucket/a/new/`` (a grant on the new folder itself). Ensuring
a nested path needs it for each folder of the path.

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
# Not built yet: a folder held on its own doesn't let the user create in it
FOLDER_ON_ITS_OWN = pytest.mark.xfail(strict=True, reason="a folder held on its own doesn't let the user create in it")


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
    ("write", "bucket/a/new/"),
    # The folder it's created in, held on its own
    pytest.param(("write", "bucket/a/"), marks=FOLDER_ON_ITS_OWN),
])
def test_write_on_the_new_folder_or_where_it_goes_allows_creating_it(making, grant):
    assert created(making, grant)


@pytest.mark.parametrize("grant", [
    ("write", "bucket/a/b/c.txt"),
    ("write", "bucket/a/*.nii"),
    ("write", "bucket/a/b/*"),
    ("write", "bucket/a/new/deeper/*"),
    ("read", "bucket/a/*"),
    ("write", "bucket/b/*"),
    # A folder held on its own reaches nothing deeper than its own entries
    ("write", "bucket/"),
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


@FOLDER_ON_ITS_OWN
def test_a_folder_held_on_its_own_allows_ensuring_one_level_in_it(making):
    assert ensured(making, ("write", "bucket/a/"), "new")


def test_a_folder_held_on_its_own_does_not_allow_ensuring_two_levels_in_it(making):
    # "deeper" would be created in /a/new/, which the user doesn't hold
    assert not ensured(making, ("write", "bucket/a/"), "new/deeper")


@pytest.mark.parametrize("grant", [
    ("write", "bucket/a/b/c.txt"),
    ("write", "bucket/a/*.nii"),
    # Holds the deepest folder but not "new", which ensuring the path may create
    ("write", "bucket/a/new/deeper/*"),
    ("read", "bucket/a/*"),
])
def test_write_on_only_part_of_a_path_does_not_allow_ensuring_it(making, grant):
    assert not ensured(making, grant)
