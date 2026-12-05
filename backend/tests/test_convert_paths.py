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
    ("bucket/(a|b)/.*", None),
    ("bucket/folder/sub.*", None),
    ("/bucket/folder/.*", "bucket/folder/*"),
    ("/bucket/folder/scan.nii.gz", "bucket/folder/scan.nii.gz"),
    ("bucket/notes, draft.txt", None),
    ("bucket/shared/../secret.txt", None),
])
def test_stored_paths_are_rewritten_or_left_for_a_person(stored, converted):
    assert conversion().literal(stored) == converted


@NO_CONVERSION
@pytest.mark.parametrize("stored, converted", [
    (".*", "*"),
    ("*", "*"),
    ("read", "read"),
    ("read|write", None),
    ("r.*", None),
])
def test_stored_actions_are_rewritten_or_left_for_a_person(stored, converted):
    assert conversion().literal_action(stored) == converted
