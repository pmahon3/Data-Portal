# backend/tests/test_policy_tree.py
"""
A user's policies read as their policy tree, one name of a path at a time: it must answer as one glob
over each whole path does (tests/glob_reference.py), nothing below a folder that isn't covered may be, everything below a folder held whole must be, and a folder's
children must each cost one step from the folder.

Verifies: AC-1, AC-5, AC-11 (docs/requirements/access-control.md)
"""

import importlib
import random
from collections import Counter

import pytest

from core.utils.policy_paths import InvalidPolicyPathError, is_safe_request_path, saved_policy_path
from glob_reference import decides

ACTIONS = ["read", "write", "*"]
# Names chosen to sit close to each other: a pattern's characters, a hidden file, letter case,
# brackets, braces and a backslash that mean themselves
NAMES = ["b", "c", "f", "sub-01", "anat", ".hidden", "t1.nii", "T1.NII", "a?.txt", "x[1].nii", "{a,b}",
         "a]", "[a", "a\\b", "*", "?", "notes.txt"]
WILDS = ["*", "sub-*", "*.nii", "**", "?1.nii", "[ab]*", "t?.nii", "[!a]*", "[a-c]*", "a\\*", "*]", "[a"]
# Names the save check refuses: a request with one is refused, a policy with one grants nothing
UNCHECKED = ["", ".", "..", "a**b", "**x"]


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


def _by_glob(policies: list[tuple[str, str]], request: str, action: str) -> bool:
    """What one glob over each whole path decides: some policy for the action, or for "*", covers the request."""
    return decides(policies, request, action)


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


@pytest.mark.parametrize("checked", [True, False], ids=["saved policies", "policies written without the save check"])
def test_the_policy_tree_answers_as_a_glob_over_the_whole_path_does(checked):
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
            expected = [_by_glob(policies, request, action) for request in requests]
            assert tree.decide_all(requests, action) == expected, (policies, action)
            for request, covered in zip(requests, expected):
                assert tree.decide(request, action) is covered, (policies, request, action)
    # Every shape is drawn often enough to be compared
    assert min(shapes[shape] for shape in
               ["everything", "directly in a folder", "a folder at any depth", "pattern", "file"]) >= 30, shapes


def test_nothing_is_covered_below_a_folder_that_isnt_and_everything_is_below_a_folder_held_whole():
    rng = random.Random(20261214)
    whole_folders = hidden_folders = 0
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
                # A folder that isn't covered: nothing below is, so a listing or a traversal can leave
                # it out. Held whole: everything below is, so a step there looks at no policy; only paths
                # the routes accept count (one with an empty or ".." part is refused before any policy is read)
                hidden = not tree.allowed(state)
                assert hidden is not _by_glob(policies, request, action), (policies, request, action)
                whole = state.whole and is_safe_request_path(request)
                hidden_folders += hidden
                whole_folders += whole
                for _ in range(4):
                    below = _below(rng, request)
                    if hidden:
                        assert not _by_glob(policies, below, action), (policies, request, below, action)
                    if whole and is_safe_request_path(below):
                        assert _by_glob(policies, below, action), (policies, request, below, action)
    # Both happen often enough to be checked
    assert hidden_folders >= 1000 and whole_folders >= 300, (hidden_folders, whole_folders)


def test_a_badly_formed_request_is_refused_and_a_badly_formed_policy_grants_nothing():
    policies = [("*/raw/*", "read"), ("b/a?.txt", "read"), ("b/f/", "write"), ("b//x.nii", "read"),
                ("/c/x", "read"), ("b/./y", "read"), ("b/a**/z", "read")]
    tree = _tree(policies)
    # A request with an empty or "." name is refused, even one a policy spells out,
    # and a policy with one, or with "**" inside a name, grants nothing
    for request in ["b//x.nii", "b//", "/c/x", "/", "b/./y", "b/./", "b/ab/z", "b/a/z"]:
        assert not tree.decide(request, "read"), request
    assert not tree.decide("b/f/", "write"), "a policy ending in an empty name grants nothing"
    assert tree.decide("c/raw/x.nii", "read") and tree.decide("b/ab.txt", "read")


def test_a_step_below_a_folder_held_whole_looks_at_no_policy_however_many_are_nested_in_it():
    # A step costs the places in play. Below "b/**" everything is granted already, so the grants
    # nested in it ("b/n/**", "b/n/n/**", ...) add nothing and must not add places (AC-11)
    nested = [("b/" + "n/" * depth + "**", "read") for depth in range(50)]
    nested += [("b/" + "n/" * depth + "*", "read") for depth in range(50)]
    tree = _tree(nested + [("c/x.nii", "read")])
    state, in_play = tree.start("read"), []
    for part in ["b/"] + ["n/"] * 50 + ["t1.nii"]:
        state = tree.step(state, part)
        in_play.append(len(state.at) + len(state.within))
        assert tree.allowed(state)
    assert max(in_play) <= 3, in_play
    # A badly formed name below it is still refused
    assert not tree.decide("b/n//x.nii", "read") and not tree.decide("b/n/../c/x.nii", "read")


def test_a_child_is_decided_from_its_folders_state_in_one_step_without_matching_the_policies(monkeypatch):
    # A listing steps each child from its folder's state: deciding one costs lookups, not a walk back up
    # the folders above it or a match against the held policies (AC-11)
    deep = "b/" + "".join(f"d{i}/" for i in range(30))
    policies = [(f"{deep}keep{i}/*", "read") for i in range(1000)] + [(f"{deep}f{i}.nii", "read") for i in range(1000)]
    policies += [(f"{deep}all/**", "read"), ("c/**", "read"), ("**", "write")]
    tree = _tree(policies)
    names = [f"f{i}.nii" if i % 2 else f"keep{i}/" for i in range(10000)] + ["all/"]
    # The glob over the policies that could reach the child: those naming it, and those that don't name one
    naming = {}
    for policy in policies:
        if policy[0].startswith(deep):
            naming.setdefault(policy[0][len(deep):].split("/")[0], []).append(policy)
    generic = policies[-3:]
    expected = [_by_glob(naming.get(name.rstrip("/"), []) + generic, deep + name, "read") for name in names]
    state = _walk(tree, deep, "read")
    stepped = _steps(monkeypatch)
    calls = Counter()
    module = importlib.import_module("core.utils.policy_tree")

    def counting(part, _original=module.name_matcher):
        calls[part] += 1
        return _original(part)

    monkeypatch.setattr(module, "name_matcher", counting)
    decided = [tree.allowed(tree.step(state, name)) for name in names]
    assert calls == Counter(), calls
    assert sum(stepped.values()) == len(names)
    assert decided == expected and any(decided) and not all(decided)
    assert tree.step(state, "all/").whole and not tree.allowed(tree.step(state, "gone/"))


def test_many_paths_are_decided_stepping_each_folder_they_share_once_and_nothing_below_one_that_isnt_covered(monkeypatch):
    tree = _tree([("b/f/*", "read"), ("b/g/**", "read")])
    paths = [f"b/{folder}/{name}" for folder in ("f", "g", "h") for name in ("x.nii", "y.nii", "s/z.nii")]
    stepped = _steps(monkeypatch)
    answers = tree.decide_all(paths, "read")
    assert answers == [_by_glob([("b/f/*", "read"), ("b/g/**", "read")], path, "read") for path in paths]
    # "b/" once, each folder once; "b/h/" isn't covered, so nothing below it is stepped ("b/f/s/" is covered:
    # "b/f/*" matches the folder by name)
    assert stepped["b/"] == 1 and stepped["f/"] == stepped["g/"] == stepped["h/"] == 1
    assert stepped["x.nii"] == 2 and stepped["s/"] == 2 and stepped["z.nii"] == 2




@pytest.mark.xfail(strict=True, reason="A file's name is tried against every pattern held at its level, also "
                                       "those that need another file ending: a check costs more the more "
                                       "patterns a user holds")
def test_a_name_is_tried_only_against_the_patterns_its_ending_allows(monkeypatch):
    # "*.json" can't match "t1.nii": a pattern whose last characters fix a file ending is tried only on
    # names with that ending, so 20 patterns for 20 endings cost a file one try, not 20 (AC-11)
    module = importlib.import_module("core.utils.policy_tree")
    compile_matcher, tried = module.name_matcher, []

    def counting(part):
        matcher = compile_matcher(part)
        return lambda name: tried.append(part) or matcher(name)

    monkeypatch.setattr(module, "name_matcher", counting)
    endings = ["json", "tsv", "edf", "nii.gz", "txt", "csv", "mat", "h5", "png", "nii"]
    tree = _tree([(f"b/**/*.{ending}", "read") for ending in endings] + [("b/**/sub-*", "read")])
    assert tree.decide("b/f/t1.nii", "read")
    assert sorted(tried) == ["*.nii", "sub-*", "sub-*"], tried
    # The answers are those of every pattern tried: an ending the patterns don't fix, none, and two dots
    assert tree.decide("b/f/sub-01", "read") and tree.decide("b/f/x.nii.gz", "read")
    assert not tree.decide("b/f/README", "read") and not tree.decide("b/f/t1.NII", "read")
    assert not tree.decide("b/f/nii", "read") and not tree.decide("b/f/x.gz.nii.bak", "read")
    patterns = ["b/*.[nN]ii", "b/t1.*", "b/*.", "b/\\*.nii", "b/*.d/x?.nii"]
    for path in ["b/t1.NII", "b/t1.bak", "b/t1.", "b/*.nii", "b/a.d/x1.nii"]:
        assert _tree([(pattern, "read") for pattern in patterns]).decide(path, "read"), path
    for path in ["b/t2.NIIx", "b/t2", "b/a.mii", "b/a.e/x1.nii", "b/a.d/x1.NII"]:
        assert not _tree([(pattern, "read") for pattern in patterns]).decide(path, "read"), path
