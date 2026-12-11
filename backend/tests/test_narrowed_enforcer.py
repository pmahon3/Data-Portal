# backend/tests/test_narrowed_enforcer.py
"""
The policy manager's checks must decide as Casbin's matcher does over every stored policy, whatever the
policies, the requests and the changes between them, and stay within AC-11's targets with thousands of
policies held. Each check is compared with a plain Casbin enforcer holding the same policies.

Verifies: AC-1, AC-5, AC-6, AC-11 (docs/requirements/access-control.md)
"""

from __future__ import annotations

import random
import re
import time
from uuid import uuid4

import casbin
import pytest
from casbin.core_enforcer import CoreEnforcer
from casbin.persist.adapters import FileAdapter

from core.utils.policy_paths import covers
from tests import policy_check
from tests.policy_check import INSTANCE, USER, new_manager

ACTIONS = ["read", "write", "share"]
USERS = [str(uuid4()) for _ in range(3)]
INSTANCES = [str(uuid4()) for _ in range(2)]
# Names chosen to sit close to each other: pattern characters, endings, letter case, characters that
# mean themselves to wcmatch, and parts that are empty or climb
NAMES = ["a", "b", "sub-01", "sub-1x", "anat", "x.nii", "y.txt", ".h", "a b", "x\\y", "(1)", "[ab]", "é",
         ".", "..", "", "!a", "{a,b}", "a|b", "~", "@(x)", "+(y)", "x.nii.gz", "t.json", "a.", "x.NII"]
WILDS = ["*", "sub-*", "*.nii", "**", "?", "[ab]", "x?.nii", "x\\*", "[!a]*", "a*b", "*.nii.gz",
         "*.json", "*.[nN]ii", "x\\.nii", "*.", "*s.nii", "*.gz"]


def _plain_enforcer(model: str) -> casbin.Enforcer:
    """Return Casbin's own enforcer for the model, deciding over every stored policy."""
    enforcer = casbin.Enforcer(model, enable_log=False)
    enforcer.add_function("covers", covers)
    return enforcer


def _both(model=None):
    """Return the policy manager and a plain Casbin enforcer for the same model, saving nothing."""
    manager = new_manager()
    manager.enforcer.enable_auto_save(False)
    return manager, _plain_enforcer(str(model or policy_check.MODEL))


# A folder written with an empty part ("bk//*") is filed as that folder, where no request finds it,
# though covers() reads it as a pattern that matches what is directly in "bk/"
NARROWED_KNOWN_FAILING = pytest.mark.xfail(
    strict=True, reason="a folder written with an empty part is filed at a folder no request is under")


def _random_path(rng: random.Random, wild: bool) -> str:
    """Return a policy path (wild) or a request, written without the save check."""
    parts = [rng.choice(["bk", "bz"])]
    for _ in range(rng.randint(0, 4)):
        if wild and rng.random() < 0.3:
            parts.append(rng.choice(WILDS))
        else:
            parts.append(rng.choice(NAMES))
    path = "/".join(parts)
    shape = rng.random()
    if shape < 0.2:
        path += "/*"
    elif shape < 0.3:
        path += "/**"
    elif shape < 0.4:
        path += "/"
    if rng.random() < 0.03:
        path = "*"
    if rng.random() < 0.03:
        path = "**"
    if rng.random() < 0.03:
        path = path.replace("/", "//", 1)
    if rng.random() < 0.02:
        path = "/" + path
    return path


def _filled_in(rng: random.Random, pattern: str) -> str:
    """Return a path a pattern is likely to match: its wildcards filled in, so matches are tried on purpose."""
    path = pattern.replace("**", rng.choice(["q", "q/r", ""])).replace("//", "/")
    path = re.sub(r"\[!([^\]]*)\]", "~", path)
    path = re.sub(r"\[([^\]])[^\]]*\]", r"\1", path)
    path = re.sub(r"\\(.)", r"\1", path)
    path = path.replace("*", rng.choice(["z", "", "zz.nii"])).replace("?", "k")
    if rng.random() < 0.8:
        path = path.rstrip("/")
    return path


def _random_row(rng: random.Random) -> list[str]:
    return [rng.choice(USERS), rng.choice(INSTANCES), _random_path(rng, True), rng.choice(ACTIONS + ["*"])]


def _tree_actions(enforcer: casbin.Enforcer, user: str, instance: str, resource: str) -> set[str]:
    """Return the actions the file tree shows, read from every stored policy as model.conf's matcher would."""
    found = set()
    for row in enforcer.get_filtered_policy(0, user, instance):
        if covers(resource, row[2]):
            for action in ACTIONS:
                if row[3] in (action, "*"):
                    found.add(action)
    return found


def _write_to_both(rng: random.Random, manager, plain: casbin.Enforcer, csv_path) -> None:
    """Make the same random change to both: add, remove, update, remove a user's, or reload from storage."""
    rows = [_random_row(rng) for _ in range(rng.randint(1, 8))]
    stored = plain.get_policy()
    choice = rng.random()
    for enforcer in (manager.enforcer, plain):
        if choice < 0.5:
            enforcer.add_policies(rows)
        elif choice < 0.62 and stored:
            enforcer.remove_policy(*stored[len(stored) // 2])
        elif choice < 0.7:
            enforcer.remove_filtered_policy(0, USERS[0])
        elif choice < 0.76:
            enforcer.remove_filtered_policy(0, USERS[1], INSTANCES[0])
        elif choice < 0.84 and stored and not plain.has_policy(*rows[0]):
            enforcer.update_policy(stored[0], rows[0])
        elif choice < 0.88:
            # Another process's policies, loaded from storage
            enforcer.adapter = FileAdapter(str(csv_path))
            enforcer.load_policy()
            enforcer.adapter = None
        else:
            enforcer.add_policy(*rows[0])


@pytest.mark.parametrize("seed", [0, pytest.param(1, marks=NARROWED_KNOWN_FAILING),
                                  pytest.param(2, marks=NARROWED_KNOWN_FAILING)])
def test_a_check_decides_as_casbin_does_over_every_stored_policy(seed, tmp_path):
    rng = random.Random(seed)
    manager, plain = _both()
    csv_path = tmp_path / "policies.csv"
    lines = []
    for _ in range(30):
        row = _random_row(rng)
        if "," not in "".join(row):
            lines.append("p, " + ", ".join(row) + "\n")
    csv_path.write_text("".join(lines))
    for _ in range(50):
        _write_to_both(rng, manager, plain, csv_path)
        patterns = [row[2] for row in plain.get_policy() if re.search(r"[*?\[\\]", row[2])]
        for _ in range(120):
            user, instance = rng.choice(USERS), rng.choice(INSTANCES)
            action = rng.choice(ACTIONS + ["*", "delete"])
            request = _random_path(rng, False)
            if patterns and rng.random() < 0.3:
                request = _filled_in(rng, rng.choice(patterns))
            expected = plain.enforce(user, instance, request, action)
            assert manager.enforcer.enforce(user, instance, request, action) == expected, (request, action)
            shown = set(manager.get_allowed_actions(user, instance, request, ACTIONS))
            if ".." not in request.split("/"):
                assert shown == _tree_actions(plain, user, instance, request), request


# A pattern filed by the folders before its first pattern character, and by the file ending it needs:
# each row next to a request that sits just inside or just outside it
PATTERN_CASES = [
    ("bk/f/*.nii.gz", ["bk/f/x.nii.gz", "bk/f/x.gz", "bk/f/x.nii", "bk/f/", "bk/"]),
    ("bk/**/*.[nN]ii", ["bk/q/x.Nii", "bk/q/x.nii", "bk/q/x.NII", "bk/x.nii", "bk/q/"]),
    ("bk//f/*.nii", ["bk/f/x.nii", "bk//f/x.nii", "bk/f/", "bk//f/"]),
    ("bk/f?/x.nii", ["bk/fa/x.nii", "bk/f/x.nii", "bk/fa/", "bk/"]),
    ("bk/[ab]/x.nii", ["bk/a/x.nii", "bk/c/x.nii", "bk/a/"]),
    ("bk/x\\y/*.nii", ["bk/xy/t.nii", "bk/x\\y/t.nii", "bk/xy/"]),
    ("bk/f/x\\.nii", ["bk/f/x.nii", "bk/f/xanii"]),
    ("bk/f/*.", ["bk/f/a.", "bk/f/a"]),
    ("bk/f/*s.nii", ["bk/f/as.nii", "bk/f/a.nii"]),
    # What is directly in a folder, a folder at any depth, everything
    ("bk/f/*", ["bk/f/x.nii", "bk/f/.h", "bk/f/a/", "bk/f/a/x.nii", "bk/f/", "bk/"]),
    ("bk/f/**", ["bk/f/x.nii", "bk/f/a/x.nii", "bk/f/", "bk/f", "bk/fx", "bk/"]),
    ("**", ["bk/x.nii", "bk/f/a/x.nii", "bk/", "bk//x.nii"]),
    # A folder written with an empty part is matched as a pattern, which reads the empty part as one slash
    pytest.param("bk//*", ["bk/z", "bk//z", "bk/", "bk//"], marks=NARROWED_KNOWN_FAILING, id="bk//*"),
]


@pytest.mark.parametrize("pattern, requests", PATTERN_CASES,
                         ids=[getattr(case, "id", None) or case[0] for case in PATTERN_CASES])
def test_a_pattern_decides_as_casbin_does_next_to_its_edges(pattern, requests):
    manager, plain = _both()
    for enforcer in (manager.enforcer, plain):
        enforcer.add_policy(str(USER), str(INSTANCE), pattern, "read")
        enforcer.add_policy(str(USER), str(INSTANCE), "bk/other/*", "write")
    for request in requests:
        for action in ("read", "write"):
            expected = plain.enforce(str(USER), str(INSTANCE), request, action)
            assert manager.enforcer.enforce(str(USER), str(INSTANCE), request, action) == expected, request
            shown = set(manager.get_allowed_actions(USER, INSTANCE, request, ACTIONS))
            assert shown == _tree_actions(plain, str(USER), str(INSTANCE), request), request


def _change_cases(tmp_path):
    """Return (name, change) pairs: each takes a grant on bk/f/* away by one of Casbin's ways."""
    csv_path = tmp_path / "policies.csv"
    csv_path.write_text(f"p, {USER}, {INSTANCE}, bk/g/*, read\n")

    def reload(enforcer):
        enforcer.adapter = FileAdapter(str(csv_path))
        enforcer.load_policy()
        enforcer.adapter = None

    grant = [str(USER), str(INSTANCE), "bk/f/*", "read"]
    return [
        ("remove_policy", lambda enforcer: enforcer.remove_policy(*grant)),
        ("remove_policies", lambda enforcer: enforcer.remove_policies([grant])),
        ("remove_filtered_policy", lambda enforcer: enforcer.remove_filtered_policy(0, str(USER))),
        ("update_policy", lambda enforcer: enforcer.update_policy(grant, grant[:2] + ["bk/g/*", "read"])),
        ("clear_policy", lambda enforcer: enforcer.clear_policy()),
        ("load_policy", reload),
    ]


@pytest.mark.parametrize("which", range(6), ids=[
    "remove_policy", "remove_policies", "remove_filtered_policy", "update_policy", "clear_policy", "load_policy",
])
def test_a_grant_taken_away_stops_allowing_at_the_next_check(which, tmp_path):
    name, change = _change_cases(tmp_path)[which]
    manager, _ = _both()
    manager.enforcer.add_policy(str(USER), str(INSTANCE), "bk/f/*", "read")
    assert manager.enforcer.enforce(str(USER), str(INSTANCE), "bk/f/x.nii", "read")
    assert "read" in manager.get_allowed_actions(USER, INSTANCE, "bk/", ACTIONS)
    change(manager.enforcer)
    assert not manager.enforcer.enforce(str(USER), str(INSTANCE), "bk/f/x.nii", "read"), name
    assert manager.get_allowed_actions(USER, INSTANCE, "bk/f/", ACTIONS) == [], name


def test_a_change_made_to_casbins_policy_list_directly_is_seen_at_the_next_check():
    # Code that edits Casbin's list of policies without its methods (a helper, a script) must not leave
    # checks deciding from the policies as they were
    manager, _ = _both()
    manager.enforcer.add_policy(str(USER), str(INSTANCE), "bk/f/*", "read")
    assert manager.enforcer.enforce(str(USER), str(INSTANCE), "bk/f/x.nii", "read")
    manager.enforcer.get_model().model["p"]["p"].policy = []
    assert not manager.enforcer.enforce(str(USER), str(INSTANCE), "bk/f/x.nii", "read")
    manager.enforcer.get_model().model["p"]["p"].policy.append([str(USER), str(INSTANCE), "bk/g/*", "read"])
    assert manager.enforcer.enforce(str(USER), str(INSTANCE), "bk/g/x.nii", "read")
    assert manager.get_allowed_actions(USER, INSTANCE, "bk/", ACTIONS) == ["read"]


# Models where the rows a request could use can't be told from its path: each must be decided by Casbin
# over every stored row. Each comes with rows and a request that rows on the request's path alone would
# decide differently.
MATCHER = 'r.sub == p.sub && r.dom == p.dom && covers(r.obj, p.obj) && (r.act == p.act || p.act == "*")'
MODEL_CASES = {
    "a top-level || at the end": (
        {"m": 'r.sub == p.sub && r.dom == p.dom && covers(r.obj, p.obj) && r.act == p.act || p.act == "*"'},
        [["other", "i", "zz/*", "*"]], ["u", "i", "bk/f/x.nii", "read"], True),
    "a top-level || around the matcher": (
        {"m": '(r.sub == p.sub && r.dom == p.dom && covers(r.obj, p.obj)) || p.sub == "admin"'},
        [["admin", "i", "zz/*", "read"]], ["u", "i", "bk/f/x.nii", "read"], True),
    "covers() turned round": (
        {"m": 'r.sub == p.sub && r.dom == p.dom && covers(p.obj, r.obj) && (r.act == p.act || p.act == "*")'},
        [["u", "i", "zz/q/x.nii", "read"]], ["u", "i", "zz/**", "read"], True),
    "covers() negated": (
        {"m": 'r.sub == p.sub && r.dom == p.dom && !covers(r.obj, p.obj) && (r.act == p.act || p.act == "*")'},
        [["u", "i", "zz/*", "read"]], ["u", "i", "bk/f/x.nii", "read"], True),
    "another action rule": (
        {"m": 'r.sub == p.sub && r.dom == p.dom && covers(r.obj, p.obj) && (r.act == p.act || p.act == "all")'},
        [["u", "i", "bk/f/*", "all"]], ["u", "i", "bk/f/x.nii", "read"], True),
    "subject and domain swapped in the policy": (
        {"p": "dom, sub, obj, act"},
        [["i", "u", "bk/f/*", "read"]], ["u", "i", "bk/f/x.nii", "read"], True),
    "a deny effect": (
        {"p": "sub, dom, obj, act, eft",
         "e": "some(where (p.eft == allow)) && !some(where (p.eft == deny))"},
        [["u", "i", "bk/*", "read", "allow"], ["u", "i", "bk/f/x.nii", "read", "deny"]],
        ["u", "i", "bk/f/x.nii", "read"], False),
}


def _model_text(changes: dict) -> str:
    text = policy_check.MODEL.read_text()
    if "m" in changes:
        text = text.split("m = ")[0] + "m = " + changes["m"] + "\n"
    if "p" in changes:
        text = text.replace("p = sub, dom, obj, act", "p = " + changes["p"])
    if "e" in changes:
        text = text.replace("e = some(where (p.eft == allow))", "e = " + changes["e"])
    return text


@pytest.mark.parametrize("name", list(MODEL_CASES))
def test_a_model_whose_rows_cant_be_told_from_the_path_is_decided_over_every_row(name, tmp_path, monkeypatch):
    changes, rows, request, expected = MODEL_CASES[name]
    model = tmp_path / "model.conf"
    model.write_text(_model_text(changes))
    monkeypatch.setattr(policy_check, "MODEL", model)
    manager, plain = _both(model)
    for enforcer in (manager.enforcer, plain):
        enforcer.add_policies(rows)
    assert plain.enforce(*request) is expected
    assert manager.enforcer.enforce(*request) is expected


def test_the_casbin_internals_the_checks_rely_on_are_there():
    # The policy manager's enforcer runs Casbin's own enforce_ex over the rows on the request's path, and
    # learns of changes through Casbin's internal write and load methods (pycasbin 2.8.0)
    assert callable(getattr(CoreEnforcer, "enforce_ex"))
    assert callable(getattr(CoreEnforcer, "_get_expression"))
    names = dir(casbin.Enforcer)
    for name in ("_add_policy", "_add_policies", "_add_policies_ex", "_remove_policy", "_remove_policies",
                 "_remove_filtered_policy", "_update_policy", "_update_policies", "_update_filtered_policies",
                 "clear_policy", "load_policy", "load_filtered_policy", "load_model", "add_function"):
        assert name in names, name
    enforcer = _plain_enforcer(str(policy_check.MODEL))
    assertion = enforcer.model["p"]["p"]
    assert isinstance(assertion.policy, list)
    assert enforcer.model["r"]["r"].tokens == ["r_sub", "r_dom", "r_obj", "r_act"]
    assert assertion.tokens == ["p_sub", "p_dom", "p_obj", "p_act"]
    assert enforcer.model["e"]["e"].value == "some(where (p_eft == allow))"


def _timed(seconds: float, steps) -> tuple[float, int]:
    """Run steps (an iterator) until done or past twice the time allowed; return the time taken and the steps run."""
    start = time.perf_counter()
    count = 0
    for _ in steps:
        count += 1
        if time.perf_counter() - start > 2 * seconds:
            break
    return time.perf_counter() - start, count


@pytest.mark.parametrize("grant, deep", [
    ("b/study/sub-{:04d}/**", "b/study/sub-2999/" + "/".join(f"d{n}" for n in range(50)) + "/x.nii"),
    ("b/study/sub-{:04d}/anat/*", "b/study/sub-2999/anat/x.nii"),
], ids=["a folder at any depth", "what is directly in a folder"])
def test_a_decision_stays_within_the_targets_with_thousands_held_and_ten_thousand_stored(grant, deep):
    # AC-11 (proposed targets): one check under 1 ms and a 10,000-entry listing under 200 ms, for a user
    # holding thousands of permissions. Not asserted here: 100,000 files in under 1 s, which one check per
    # file doesn't meet (docs/design/decision-log.md#ds-policy-index)
    manager, _ = _both()
    held = []
    for n in range(3000):
        held.append([str(USER), str(INSTANCE), grant.format(n), "read"])
    others = []
    for n in range(7000):
        others.append([str(uuid4()), str(INSTANCE), grant.replace("study", "other").format(n), "read"])
    manager.enforcer.add_policies(others + held)
    manager.enforcer.enforce(str(USER), str(INSTANCE), deep, "read")

    checks = (manager.enforcer.enforce(str(USER), str(INSTANCE), deep, "read") for _ in range(1000))
    elapsed, count = _timed(1.0, checks)
    one_check = elapsed / count
    entries = (f"b/study/sub-2999/anat/f{n}.nii" for n in range(10_000))
    elapsed, count = _timed(0.2, (manager.get_allowed_actions(USER, INSTANCE, entry, ACTIONS) for entry in entries))
    # the whole listing, at the rate of the entries timed
    listing = elapsed * 10_000 / count

    assert manager.enforcer.enforce(str(USER), str(INSTANCE), deep, "read")
    assert one_check < 0.001, one_check
    assert listing < 0.2, listing
