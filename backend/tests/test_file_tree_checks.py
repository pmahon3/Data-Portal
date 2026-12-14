# backend/tests/test_file_tree_checks.py
"""
The file tree shows a folder or file only if the user may take the tab's action on it and on every
folder above it, and decides each one from the folder it is in, one step each.

Calls the endpoints directly with the application's policy manager and stand-ins for the database:
no database, Keycloak or storage needed.

Verifies: AC-1, AC-11 (docs/requirements/access-control.md)
"""

import asyncio
import importlib
import json
import os
from collections import Counter
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:1/test")  # read at import, never used

from api.v0_1.endpoints import file_tree_db as endpoint  # noqa: E402
from core.utils.policy_paths import covers  # noqa: E402
from policy_check import INSTANCE, USER, granted  # noqa: E402

BUCKET = "b"
GRANTS = [("read", "b/f/*"), ("read", "b/g/**"), ("write", "b/h/z")]
# id -> (full path, parent id); files: id -> (key, folder id)
FOLDERS = {1: ("/", None), 2: ("/f/", 1), 3: ("/f/s/", 2), 4: ("/g/", 1), 5: ("/g/t/", 4), 6: ("/h/", 1)}
FILES = {11: ("top.txt", 1), 12: ("f/a.nii", 2), 13: ("f/b.txt", 2), 14: ("f/s/c.nii", 3), 15: ("g/x", 4),
         16: ("g/t/y", 5), 17: ("h/z", 6)}


def _folder(number):
    path, parent = FOLDERS[number]
    return SimpleNamespace(id=number, full_path=path, parent_id=parent, bucket=BUCKET,
                           name=path.strip("/").split("/")[-1] or BUCKET)


def _file(number):
    key, folder = FILES[number]
    return SimpleNamespace(id=number, key=key, folder_id=folder, bucket=BUCKET, name=key.split("/")[-1])


class Session:
    """Answers the endpoint's queries in the order it makes them."""

    def __init__(self, *answers):
        self.answers = list(answers)

    async def execute(self, statement):
        rows = self.answers.pop(0)
        return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows), scalar_one_or_none=lambda: rows)


USERS = SimpleNamespace(get_user_uuid=lambda name: USER)
INSTANCES = SimpleNamespace(
    get_instance_by_uuid=lambda uuid: SimpleNamespace(agent=SimpleNamespace(fetch_all_buckets=lambda: [BUCKET])))
TOKEN = {"preferred_username": "alice"}


def _covered(resource: str, action: str) -> bool:
    return any(held in (action, "*") and covers(resource, path) for held, path in GRANTS)


def _shown_by_one_check_each(action: str) -> set[str]:
    """The ids the tree should show: each folder and file covered, under folders that are shown."""
    shown = set()
    for number in sorted(FOLDERS, key=lambda number: FOLDERS[number][0]):
        path, parent = FOLDERS[number]
        if (parent is None or str(parent) in shown) and _covered(BUCKET + path, action):
            shown.add(str(number))
    files = {f"file-{number}" for number, (key, folder) in FILES.items()
             if str(folder) in shown and _covered(f"{BUCKET}/{key}", action)}
    return shown | files


def _full_tree(action: str) -> set[str]:
    session = Session([_folder(1)], [_folder(number) for number in sorted(FOLDERS, key=lambda n: FOLDERS[n][0])],
                      [_file(number) for number in FILES])
    response = asyncio.run(endpoint.dashboard_db(str(INSTANCE), action, TOKEN, session, USERS, granted(*GRANTS),
                                                 INSTANCES))
    return {asset["id"] for asset in json.loads(response.body)["assets"]}


def _children(parent: int, action: str, monkeypatch) -> set[str]:
    async def no_children(session, bucket, folder_id):
        return False

    monkeypatch.setattr(endpoint, "has_folder_children", no_children)
    session = Session(_folder(parent), [_folder(n) for n, (_, up) in FOLDERS.items() if up == parent],
                      [_file(n) for n, (_, folder) in FILES.items() if folder == parent])
    response = asyncio.run(endpoint.dashboard_children_db(str(INSTANCE), action, parent, TOKEN, session, USERS,
                                                          granted(*GRANTS), INSTANCES))
    return {asset["id"] for asset in json.loads(response.body)["assets"]}


def _steps(monkeypatch) -> Counter:
    """Count the steps the policy trees take, by the part stepped."""
    machine = importlib.import_module("core.utils.policy_tree").Machine
    stepped, step = Counter(), machine.step

    def counting(self, state, part):
        stepped[part] += 1
        return step(self, state, part)

    monkeypatch.setattr(machine, "step", counting)
    return stepped


@pytest.mark.parametrize("action", ["read", "write"])
def test_the_full_tree_shows_what_one_check_each_allows_under_folders_it_shows(action):
    shown = _full_tree(action)
    assert shown == _shown_by_one_check_each(action)
    assert shown


@pytest.mark.parametrize("parent", [2, 4, 6])
def test_a_folders_children_are_those_one_check_each_allows(parent, monkeypatch):
    children = {str(n) for n, (_, up) in FOLDERS.items() if up == parent}
    children |= {f"file-{n}" for n, (_, folder) in FILES.items() if folder == parent}
    expected = {child for child in children if child in _shown_by_one_check_each("read")}
    if str(parent) in _shown_by_one_check_each("read"):
        assert _children(parent, "read", monkeypatch) == expected
    else:
        with pytest.raises(endpoint.HTTPException):
            _children(parent, "read", monkeypatch)


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="the file tree checks each folder and file from the top, matching every policy")
def test_the_full_tree_decides_each_folder_and_file_in_one_step_from_its_folder(monkeypatch):
    stepped = _steps(monkeypatch)
    _full_tree("read")
    # The bucket, then each folder and file whose folder is shown: /f/, /f/s/, /g/, /g/t/, /h/ and
    # top.txt, f/a.nii, f/b.txt, f/s/c.nii, g/x, g/t/y (h/z is under a folder not shown)
    assert sum(stepped.values()) == 1 + 5 + 6, stepped


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="the file tree checks each folder and file from the top, matching every policy")
def test_a_folders_children_are_each_decided_in_one_step_from_the_folder(monkeypatch):
    stepped = _steps(monkeypatch)
    _children(2, "read", monkeypatch)
    # "b/" and "f/" for the folder, then one step each for s/, a.nii and b.txt
    assert sum(stepped.values()) == 2 + 3, stepped
