# backend/tests/test_convert_paths.py
"""
Converting stored policy paths to literal paths

The one-off conversion rewrites the regular expressions the policy form suggested, keeps paths that
were already literal, and leaves anything else for a person.
"""

import pytest

NO_CONVERSION = pytest.mark.xfail(strict=True, reason="stored policies can't be converted: there is no conversion")


def conversion():
    """The conversion module, imported when a test runs."""
    from core.services.policies import convert_paths
    return convert_paths


@NO_CONVERSION
@pytest.mark.parametrize("stored, converted", [
    (".*", "*"),
    ("bucket/folder/.*", "bucket/folder/*"),
    ("bucket/folder/scan.nii.gz", "bucket/folder/scan.nii.gz"),
    ("bucket/brackets/a[b.bin", None),
    ("bucket/folder/sub.*", None),
    ("/bucket/folder/.*", "bucket/folder/*"),
    ("*", "*"),
    ("bucket/folder/*", "bucket/folder/*"),
])
def test_stored_paths_are_rewritten_or_left_for_a_person(stored, converted):
    assert conversion().literal(stored) == converted


@NO_CONVERSION
@pytest.mark.parametrize("stored, converted", [
    (".*", "*"),
    ("*", "*"),
    ("read", "read"),
    ("read|write", None),
])
def test_stored_actions_are_rewritten_or_left_for_a_person(stored, converted):
    assert conversion().literal_action(stored) == converted


class Rules:
    """Stands in for the MongoDB collection of stored policies, given as (path, action)."""

    def __init__(self, *policies):
        self.rows = [{"_id": number, "ptype": "p", "v0": "user", "v1": "instance", "v2": path, "v3": action}
                     for number, (path, action) in enumerate(policies)]

    def find(self, query):
        return [dict(row) for row in self.rows if row["ptype"] == query["ptype"]]

    def update_one(self, query, change):
        self.rows[query["_id"]].update(change["$set"])

    def stored(self):
        return [(row["v2"], row["v3"]) for row in self.rows]


STORED = [("bucket/f/.*", ".*"), ("bucket/a.txt", "read"), ("bucket/f/sub.*", "read")]


@NO_CONVERSION
@pytest.mark.parametrize("apply, stored_after", [
    pytest.param(False, STORED, id="a report changes nothing"),
    pytest.param(True, [("bucket/f/*", "*")] + STORED[1:], id="applying rewrites what it can"),
])
def test_the_conversion_rewrites_stored_policies_only_when_applying(apply, stored_after, monkeypatch, capsys):
    rules = Rules(*STORED)
    monkeypatch.setattr(conversion(), "get_mongo_database", lambda: {"casbin_rule": rules})
    assert conversion().main(apply) == 1, "one path is left for a person, so the run says so"
    assert rules.stored() == stored_after
    assert "review by hand: user user instance instance path 'bucket/f/sub.*'" in capsys.readouterr().out


@NO_CONVERSION
def test_the_conversion_succeeds_when_nothing_is_left_for_a_person(monkeypatch):
    monkeypatch.setattr(conversion(), "get_mongo_database", lambda: {"casbin_rule": Rules(STORED[0], STORED[1])})
    assert conversion().main(True) == 0


@NO_CONVERSION
def test_a_second_run_leaves_what_the_first_rewrote(monkeypatch):
    rules = Rules(STORED[0], STORED[1])
    monkeypatch.setattr(conversion(), "get_mongo_database", lambda: {"casbin_rule": rules})
    conversion().main(True)
    rewritten = rules.stored()
    assert conversion().main(True) == 0, "a rewritten path is not left for a person the second time"
    assert rules.stored() == rewritten
