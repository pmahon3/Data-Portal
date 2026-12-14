# backend/tests/test_policy_tree.py
"""
A user's policies read as their policy tree, one name of a path at a time: it must answer as covers()
does over every policy, its full and dead answers must hold for everything below, and a folder's
children must each cost one step from the folder.

Verifies: AC-1, AC-5, AC-11 (docs/requirements/access-control.md)
"""

import importlib
import random
from collections import Counter

import pytest

from core.utils import policy_paths
from core.utils.policy_paths import InvalidPolicyPathError, covers, is_safe_request_path, saved_policy_path

ACTIONS = ["read", "write", "*"]
# Names chosen to sit close to each other: a pattern's characters, a hidden file, letter case,
# brackets, braces and a backslash that mean themselves
NAMES = ["b", "c", "f", "sub-01", "anat", ".hidden", "t1.nii", "T1.NII", "a?.txt", "x[1].nii", "{a,b}",
         "a]", "[a", "a\\b", "*", "?", "notes.txt"]
WILDS = ["*", "sub-*", "*.nii", "**", "?1.nii", "[ab]*", "t?.nii", "[!a]*", "[a-c]*", "a\\*", "*]", "[a"]
# Paths written without the save check: decided as covers() decides them all the same
UNCHECKED = ["", ".", "..", "a**b", "**x"]
MISSING = pytest.mark.xfail(strict=True, raises=ImportError,
                            reason="no policy tree yet: a path is decided by matching it against every policy")


def _tree(policies):
    return importlib.import_module("core.utils.policy_tree").PolicyTree(policies)


def _random_policy(rng: random.Random, checked: bool = True) -> str | None:
    """
    Return a policy path as the save check leaves it, or None if it refuses the one drawn; with
    checked=False, the path as drawn, now and then with an empty, "." or ".." part.
    """
    if rng.random() < 0.03:
        return "**"
    parts = [rng.choice(["b", "c"])]
    for _ in range(rng.randint(0, 3)):
        parts.append(rng.choice(WILDS) if rng.random() < 0.35 else rng.choice(NAMES))
    if not checked and rng.random() < 0.2:
        parts.insert(rng.randint(0, len(parts)), rng.choice(UNCHECKED))
    shape = rng.random()
    if shape < 0.25:
        parts.append("*")
    elif shape < 0.4:
        parts.append("**")
    path = "/".join(parts)
    if not checked:
        return path
    try:
        return saved_policy_path(path)
    except InvalidPolicyPathError:
        return None


def _random_request(rng: random.Random) -> str:
    """Return a requested file or folder, now and then with an empty, "." or ".." part."""
    parts = [rng.choice(["b", "c"])] + [rng.choice(NAMES) for _ in range(rng.randint(0, 4))]
    if rng.random() < 0.08:
        parts.insert(rng.randint(1, len(parts)), rng.choice(["", ".", ".."]))
    path = "/".join(parts)
    if rng.random() < 0.4 or len(parts) == 1:
        path += "/"
    return path


def _shape(path: str) -> str:
    """Name the shape of a policy path, to count that the random policies reach each one."""
    if path == "**":
        return "everything"
    folder, _, last = path.rpartition("/")
    if last in ("*", "**") and not any(character in folder for character in "*?[\\"):
        return "directly in a folder" if last == "*" else "a folder at any depth"
    if any(character in path for character in "*?["):
        return "pattern"
    return "file"


def _by_covers(policies: list[tuple[str, str]], request: str, action: str) -> bool:
    """What model.conf's matcher decides: some policy for the action, or for "*", covers the request."""
    return any(held in (action, "*") and covers(request, path) for path, held in policies)


def _walk(tree, request: str, action: str):
    """Return the tree's state after stepping from the top by each part of the request."""
    state = tree.start(action)
    for part in importlib.import_module("core.utils.policy_tree").parts_of(request):
        state = tree.step(state, part)
    return state


def _below(rng: random.Random, folder: str) -> str:
    """Return a file or folder somewhere below a folder."""
    path = folder + "/".join(rng.choice(NAMES) for _ in range(rng.randint(1, 3)))
    return path + "/" if rng.random() < 0.4 else path


def _steps(monkeypatch) -> Counter:
    """Count the steps the trees take, by the part stepped."""
    machine = importlib.import_module("core.utils.policy_tree").Machine
    stepped, step = Counter(), machine.step

    def counting(self, state, part):
        stepped[part] += 1
        return step(self, state, part)

    monkeypatch.setattr(machine, "step", counting)
    return stepped


@MISSING
@pytest.mark.parametrize("checked", [True, False], ids=["saved policies", "policies written without the save check"])
def test_the_policy_tree_answers_as_covers_does_over_every_policy(checked):
    rng = random.Random(20261213 + checked)
    shapes = Counter()
    for _ in range(300):
        policies = []
        for _ in range(rng.randint(1, 8)):
            path = _random_policy(rng, checked)
            if path is not None:
                policies.append((path, rng.choice(ACTIONS)))
                shapes[_shape(path)] += 1
        tree = _tree(policies)
        requests = [_random_request(rng) for _ in range(60)]
        for action in ACTIONS:
            expected = [_by_covers(policies, request, action) for request in requests]
            assert tree.decide_all(requests, action) == expected, (policies, action)
            for request, covered in zip(requests, expected):
                assert tree.decide(request, action) is covered, (policies, request, action)
                assert tree.allowed(_walk(tree, request, action)) is covered, (policies, request, action)
    # Every shape is drawn often enough to be compared
    assert min(shapes[shape] for shape in
               ["everything", "directly in a folder", "a folder at any depth", "pattern", "file"]) >= 30, shapes


@MISSING
def test_full_and_dead_hold_for_everything_below_and_dead_is_exactly_not_covered():
    rng = random.Random(20261214)
    full_folders = dead_folders = 0
    for _ in range(300):
        policies = []
        for _ in range(rng.randint(1, 8)):
            path = _random_policy(rng)
            if path is not None:
                policies.append((path, rng.choice(ACTIONS)))
        tree = _tree(policies)
        for _ in range(100):
            request = _random_request(rng)
            if not request.endswith("/"):
                continue
            for action in ACTIONS:
                state = _walk(tree, request, action)
                # Dead: nothing below is covered, so a listing can leave the folder out; a folder covers()
                # refuses is dead, so pruning leaves out exactly the folders it hides
                assert tree.dead(state) is not _by_covers(policies, request, action), (policies, request, action)
                # Full: everything below is covered, so its files need no check of their own; only paths
                # the routes accept count (a path with an empty or ".." part is refused before any policy is read)
                full = tree.full(state) and is_safe_request_path(request)
                dead_folders += tree.dead(state)
                full_folders += full
                for _ in range(4):
                    below = _below(rng, request)
                    if tree.dead(state):
                        assert not _by_covers(policies, below, action), (policies, request, below, action)
                    if full and is_safe_request_path(below):
                        assert _by_covers(policies, below, action), (policies, request, below, action)
    # Both answer yes often enough to be checked
    assert dead_folders >= 1000 and full_folders >= 300, (dead_folders, full_folders)


SHAPES = [
    pytest.param("b/f/*", ["b/f/x.nii", "b/f/.hidden", "b/f/a/", "b/f/", "b/"],
                 ["b/f/a/x.nii", "b/f/a/b/", "b/f//x", "b/fx", "b/f", "b/g/x"], id="directly in a folder"),
    pytest.param("b/f/**", ["b/f/", "b/f/x.nii", "b/f/a/.hidden/x", "b/f/a/b/", "b/"],
                 ["b/f//x", "b/fx", "b/f", "b/g/x"], id="a folder at any depth"),
    pytest.param("**", ["b/", "b/x", "c/.hidden/a/", "b"], ["b//x", "b//"], id="everything"),
    pytest.param("b/f/*.nii", ["b/f/x.nii", "b/f/x.nii/", "b/f/", "b/"], ["b/f/x.txt", "b/f/a/x.nii"],
                 id="a pattern, which also matches a folder by name"),
    pytest.param("b/**/x", ["b/x", "b/c/d/x", "b/x/", "b/c/"], ["b/c/x/y", "b/cx"], id="any folders between"),
    pytest.param("b/f/x.nii", ["b/f/x.nii", "b/f/", "b/"], ["b/f/x.nii/", "b/f/X.NII", "b/f/x.nii/a"],
                 id="a file, compared as text"),
]


@MISSING
@pytest.mark.parametrize("policy, covered, not_covered", SHAPES)
def test_each_shape_of_grant_reaches_only_the_depth_it_is_written_to(policy, covered, not_covered):
    tree = _tree([(policy, "read")])
    for request in covered + not_covered:
        expected = request in covered
        assert _by_covers([(policy, "read")], request, "read") is expected, request
        assert tree.decide(request, "read") is expected, request


@MISSING
def test_the_policy_tree_answers_as_covers_does_for_paths_written_without_the_save_check():
    policies = [("*/raw/*", "read"), ("b/a?.txt", "read"), ("b/f/", "write"), ("b//x.nii", "read"),
                ("b/f/**/*.nii", "read"), ("b/[ab]*/x", "read"), ("/c/x", "read"), ("b/./y", "read"),
                ("b/a**/z", "read"), ("b/[a/c]", "read")]
    requests = ["b/", "b/f/", "b/a?.txt", "b/ab.txt", "c/raw/x.nii", "c/", "c/raw/", "b//x.nii", "b//",
                "b/f/x.nii", "b/f/g/h/x.nii", "b/f/g/", "b/a/x", "b/a/", "b/c/x", "/c/x", "/", "b/./y",
                "b/./", "b/ab/z", "b/a/z", "b/[a/c]", "b/[a/"]
    tree = _tree(policies)
    for action in ACTIONS:
        expected = [_by_covers(policies, request, action) for request in requests]
        assert [tree.decide(request, action) for request in requests] == expected, action
        assert tree.decide_all(requests, action) == expected, action


@MISSING
def test_a_child_is_decided_from_its_folders_state_in_one_step_without_matching_the_policies(monkeypatch):
    # A listing steps each child from its folder's state: deciding one costs lookups, not a walk back up
    # the folders above it or a match against the held policies (AC-11)
    deep = "b/" + "".join(f"d{i}/" for i in range(30))
    policies = [(f"{deep}keep{i}/*", "read") for i in range(1000)] + [(f"{deep}f{i}.nii", "read") for i in range(1000)]
    policies += [(f"{deep}all/**", "read"), ("c/**", "read"), ("**", "write")]
    tree = _tree(policies)
    names = [f"f{i}.nii" if i % 2 else f"keep{i}/" for i in range(10000)] + ["all/"]
    # covers() over the policies that could reach the child: those naming it, and those that don't name one
    naming = {}
    for policy in policies:
        if policy[0].startswith(deep):
            naming.setdefault(policy[0][len(deep):].split("/")[0], []).append(policy)
    generic = policies[-3:]
    expected = [_by_covers(naming.get(name.rstrip("/"), []) + generic, deep + name, "read") for name in names]
    state = _walk(tree, deep, "read")
    stepped = _steps(monkeypatch)
    calls = Counter()
    for name in ["covers", "grants", "leads_to"]:
        def counting(*args, _original=getattr(policy_paths, name), _name=name, **kwargs):
            calls[_name] += 1
            return _original(*args, **kwargs)
        monkeypatch.setattr(policy_paths, name, counting)
    decided = [tree.allowed(tree.step(state, name)) for name in names]
    assert calls == Counter(), calls
    assert sum(stepped.values()) == len(names)
    assert decided == expected and any(decided) and not all(decided)
    assert tree.full(tree.step(state, "all/")) and tree.dead(tree.step(state, "gone/"))


@MISSING
def test_many_paths_are_decided_stepping_each_folder_they_share_once_and_nothing_below_a_dead_one(monkeypatch):
    tree = _tree([("b/f/*", "read"), ("b/g/**", "read")])
    paths = [f"b/{folder}/{name}" for folder in ("f", "g", "h") for name in ("x.nii", "y.nii", "s/z.nii")]
    stepped = _steps(monkeypatch)
    answers = tree.decide_all(paths, "read")
    assert answers == [_by_covers([("b/f/*", "read"), ("b/g/**", "read")], path, "read") for path in paths]
    # "b/" once, each folder once; "b/h/" is dead, so nothing below it is stepped ("b/f/s/" is covered:
    # "b/f/*" matches the folder by name)
    assert stepped["b/"] == 1 and stepped["f/"] == stepped["g/"] == stepped["h/"] == 1
    assert stepped["x.nii"] == 2 and stepped["s/"] == 2 and stepped["z.nii"] == 2


@MISSING
def test_a_walker_answers_as_one_check_each_would_and_steps_each_child_once_from_its_folder(monkeypatch):
    policies = [("b/f/*", "read"), ("b/f/*.nii", "write"), ("b/g/**", "*")]
    tree = _tree(policies)
    walker = importlib.import_module("core.utils.policy_tree").Walker(tree, ["read", "write"])
    children = [f"b/f/{name}" for name in ("a.nii", "b.txt", "c/", "d.nii/")] + ["b/g/x", "b/h/", "b/h/x"]
    stepped = _steps(monkeypatch)
    for child in children:
        expected = [action for action in ("read", "write") if _by_covers(policies, child, action)]
        assert walker.allowed_actions(child) == expected, child
    # Per action: "b/" and "f/" once, then one step per child of "b/f/"; "g/" and "h/" once each
    assert stepped["b/"] == stepped["f/"] == stepped["h/"] == stepped["g/"] == 2
    assert all(stepped[name] == 2 for name in ("a.nii", "b.txt", "c/", "d.nii/"))
    # A path the routes refuse is allowed nothing; an action asked twice is answered once
    assert walker.allowed_actions("b/f/../g/x") == []
    assert walker.allowed_actions("b/g/x", ["read", "read", "delete"]) == ["read", "delete"]
