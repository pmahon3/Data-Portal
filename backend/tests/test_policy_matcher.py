# backend/tests/test_policy_matcher.py
"""
What a policy path covers

A policy path is a file ("bucket/folder/file.txt"), a folder on its own ("bucket/folder/": the folder,
nothing in it), a folder and everything in it ("bucket/folder/*"),
"*" for everything on the storage instance, or a glob pattern: any other path with a "*", where "*"
is any run of characters within one folder or file name, "**" any number of folders, "?" one
character and "[...]" one of the characters listed. A path without "*" is compared exactly as
written. A path the create-policy endpoint refuses can't exist, so it grants nothing.

Each table is (policies, request, expected), one per kind of policy or request; the ids say what each
row checks. Each request is decided by the storage routes' check (validate_policy) and by the file
tree's (get_allowed_actions), which must agree (allowed() in policy_check.py).

Verifies: AC-5, AC-6 (patterns), AC-1 (only the folders leading to a grant can be browsed), AC-3 (actions)
"""

import itertools

import pytest

from core.services.policies.models import Policy
from policy_check import INSTANCE, USER, allowed, manager

# Not built yet: a folder on its own can't be saved as a permission
FOLDER_ON_ITS_OWN = pytest.mark.xfail(strict=True, reason="a folder on its own (bucket/folder/) can't be saved as a permission")

# A folder on its own ("bucket/f/") is held on the folder itself: nothing inside it, at any depth
FOLDER_ITSELF = [
    pytest.param(["bucket/f/"], "bucket/f/", True, id="a folder on its own covers the folder", marks=FOLDER_ON_ITS_OWN),
    pytest.param(["bucket/f/"], "bucket/", True, id="the folders above lead to it", marks=FOLDER_ON_ITS_OWN),
    pytest.param(["bucket/f/"], "bucket/f/a.txt", False, id="it covers no file inside"),
    pytest.param(["bucket/f/"], "bucket/f/sub/", False, id="it covers no folder inside"),
    pytest.param(["bucket/f/"], "bucket/f/sub/a.txt", False, id="it covers nothing deeper"),
]

POLICY_SHAPES = [
    pytest.param(["bucket/a.txt"], "bucket/a.txt", True, id="a file covers itself"),
    pytest.param(["bucket/f/*"], "bucket/f/a.txt", True, id="a folder covers what is inside"),
    pytest.param(["/bucket/f/*"], "bucket/f/a.txt", True, id="written with a leading /, it covers the same"),
    pytest.param(["*"], "other-bucket/x.txt", True, id="everything covers any bucket"),
    pytest.param(["bucket/f"], "bucket/f/a.txt", False, id="a folder without /* covers nothing inside"),
    pytest.param(["bucket/**"], "bucket/a/b.txt", False, id="a double star at the end is refused"),
    pytest.param(["*/a.txt"], "bucket/a.txt", False, id="a star in the bucket is refused"),
    pytest.param(["bucket/f/.*"], "bucket/f/.hidden", False, id="the old form grants no hidden file either"),
]

PATTERNS = [
    pytest.param(["bucket/f/*.nii"], "bucket/f/x.nii", True, id="an ending in a folder"),
    pytest.param(["bucket/f/*.nii"], "bucket/f/a/x.nii", False, id="an ending, not in subfolders"),
    pytest.param(["bucket/f/*.nii"], "bucket/f/x.txt", False, id="another ending"),
    pytest.param(["bucket/f/*.nii"], "bucket/f/.x.nii", False, id="a star skips hidden files"),
    pytest.param(["bucket/f/**/*.nii"], "bucket/f/x.nii", True, id="any depth: directly in the folder"),
    pytest.param(["bucket/f/**/*.nii"], "bucket/f/a/b/c/x.nii", True, id="any depth: three folders down"),
    pytest.param(["s/sub-*/anat/*"], "s/sub-01/anat/x.nii", True, id="a subfolder of every participant"),
    pytest.param(["s/sub-*/anat/*"], "s/sub-01/func/x.nii", False, id="another subfolder of a participant"),
    pytest.param(["s/sub-*/anat/*"], "s/sub-01/anat/a/x.nii", False, id="a star in the last part stays in it"),
    pytest.param(["bucket/study*"], "bucket/study-secret/x.txt", False, id="a star stays in one folder"),
    pytest.param(["bucket/f/a?*.txt"], "bucket/f/a1.txt", True, id="a ? is one character"),
    pytest.param(["bucket/f/scan[12]*"], "bucket/f/scan2.nii", True, id="brackets list characters"),
    pytest.param(["bucket/f/scan[12]*"], "bucket/f/scan3.nii", False, id="a character not listed"),
    pytest.param(["bucket/f/*.nii"], "bucket//f/x.nii", False, id="a doubled slash names another path"),
    pytest.param(["bucket/f/*.nii"], "bucket/f//x.nii", False, id="a doubled slash in the folder"),
    pytest.param(["bucket/f/x{1..3}*.nii"], "bucket/f/x1a.nii", False, id="braces are not alternatives"),
    pytest.param(["bucket/f/x{1..3}*.nii"], "bucket/f/x{1..3}a.nii", True, id="braces mean themselves"),
]

REQUEST_PLACES = [
    pytest.param(["bucket/f/*"], "bucket/f/a/b/c/d/e.txt", True, id="deep inside a granted folder"),
    pytest.param(["bucket/f/*"], "bucket/f/", True, id="the granted folder itself"),
    pytest.param(["bucket/a/b/c.txt"], "bucket/a/", True, id="a folder above a granted file, to browse"),
    pytest.param(["bucket/a/b/c.txt"], "bucket/x/", False, id="a sibling of the path to a granted file"),
    pytest.param(["bucket/a.txt"], "bucket/a.txt/b", False, id="a path under a granted file"),
    pytest.param(["bucket/a.txt"], "bucket/a.txt.secret", False, id="a longer name that starts the same"),
    pytest.param(["bucket/f/*"], "bucket/f-old/x.txt", False, id="a folder starting the same"),
]

# Browsing: a folder request ("bucket/folder/") is allowed exactly when the folder leads to something a
# policy covers (AC-1). Under a pattern, that is a folder matching the pattern's parts down to its depth.
FOLDERS_TO_PATTERNS = [
    pytest.param(["s/sub-*/anat/*"], "s/sub-01/", True, id="a folder matching a star"),
    pytest.param(["bucket/f/**/*.nii"], "bucket/f/a/b/", True, id="a subfolder, at any depth"),
    pytest.param(["s/sub-*/anat/*"], "s/sub-01/func/", False, id="a sibling the pattern skips"),
    pytest.param(["bucket/*.csv"], "bucket/any/", False, id="no folder, for a pattern on the bucket's own files"),
    pytest.param(["bucket/study*"], "bucket/study-1/", False, id="a folder named like a file the pattern covers"),
    pytest.param(["s/sub-[0-9][0-9]/anat/*.nii"], "s/sub-01/anat/", True, id="brackets before the first star"),
    pytest.param(["bucket/f/**/*.nii"], "bucket/f/.hidden/", False, id="a hidden folder under any depth"),
]

# A small tree for the property below: hidden names, a folder and a file with the same name
TREE_FOLDERS = ["sub-01", "anat", "f", "x", ".h"]
TREE_FILES = ["x.nii", "a.txt", ".x.nii", "s.csv", "sub-01"]
LEADS_TO = ["b/f/*", "b/sub-*/anat/*", "b/sub-[0-9][0-9]/*/a.txt", "b/f/**/*.nii", "b/*.csv"]

DOTS_AND_TILDES = [
    pytest.param(["bucket/f/*"], "bucket/f/.hidden", True, id="a hidden file inside a granted folder"),
    pytest.param(["bucket/a.txt"], "bucket/aXtxt", False, id="a dot inside a name is a dot"),
    pytest.param(["bucket/f/*"], "bucket/f/../secret.txt", False, id="a .. in a request climbs nothing"),
    pytest.param(["bucket/f/../*"], "bucket/secret.txt", False, id="a .. in a folder policy names nothing"),
    pytest.param(["bucket/~/*"], "bucket/other/a.txt", False, id="~ is not a home directory"),
]

TEXT = [
    pytest.param(["bucket/my file.txt"], "bucket/my file.txt", True, id="a space inside a name"),
    pytest.param(["bucket/a.txt"], "bucket/a.txt ", False, id="a trailing space in a request"),
    pytest.param(["bucket/Shared/a.txt"], "bucket/shared/a.txt", False, id="case in a policy"),
    pytest.param(["bucket/f/*"], "bucket/f/a[b.bin", True, id="an open bracket in a granted folder"),
    pytest.param(["bucket/scan (1).nii"], "bucket/scan (1).nii", True, id="matched brackets in a file"),
    pytest.param(["bucket/scan[1].nii"], "bucket/scan1.nii", False, id="brackets without a star mean themselves"),
    pytest.param(["bucket/ok.txt"], "bucket/a[b.bin", False, id="a bracket does not break another grant"),
    pytest.param(["bucket/a.txt"], "bucket/*", False, id="a star in a request is not a wildcard"),
]

# In a path without "*", every character means itself, including those patterns use
PATTERN_CHARACTERS = [
    pytest.param(character, id=repr(character))
    for character in ".?|"
]

ACTIONS = [
    pytest.param("read", "read", True, id="the same action"),
    pytest.param("*", "write", True, id="every action covers write"),
    pytest.param("write", "read", False, id="another action"),
    pytest.param("read", "readwrite", False, id="an action is a whole word"),
    pytest.param(".*", "write", False, id="a pattern is not every action"),
]


@pytest.mark.parametrize("policies, request_path, expected", POLICY_SHAPES)
def test_a_policy_of_each_shape_covers_exactly_what_it_names(policies, request_path, expected):
    """AC-5. A file, a folder ending in /*, or everything; a path that names nothing is refused."""
    assert allowed(policies, request_path) is expected


@pytest.mark.parametrize("policies, request_path, expected", PATTERNS)
def test_a_pattern_covers_the_files_it_matches(policies, request_path, expected):
    """AC-5, AC-6. A glob pattern covers exactly the paths it matches, including files added later."""
    assert allowed(policies, request_path) is expected


@pytest.mark.parametrize("policies, request_path, expected", REQUEST_PLACES)
def test_a_request_is_judged_by_where_it_sits_in_the_tree(policies, request_path, expected):
    """AC-5, AC-1. Covered if inside the grant; the folders above a granted file can be browsed."""
    assert allowed(policies, request_path) is expected


@pytest.mark.parametrize("policies, folder, expected", FOLDERS_TO_PATTERNS)
def test_the_folders_leading_to_a_pattern_can_be_browsed(policies, folder, expected):
    """AC-1. A user can open the folders on the way to what a pattern covers."""
    assert allowed(policies, folder) is expected


@pytest.mark.parametrize("policy", LEADS_TO)
def test_a_folder_is_opened_exactly_when_it_leads_to_something_covered(policy):
    """AC-1, over every folder up to two deep in a small tree: opened when a file under it is covered."""
    policies = manager([policy])

    def read(path):
        return policies.validate_policy(Policy(user_uuid=USER, instance_uuid=INSTANCE, resource=path, action="read"))

    folders = ["b/"]
    for depth in (1, 2, 3):
        folders += ["b/" + "/".join(names) + "/" for names in itertools.product(TREE_FOLDERS, repeat=depth)]
    covered = [folder + name for folder in folders for name in TREE_FILES if read(folder + name)]
    assert covered, "the tree holds nothing this policy covers"
    leading = {folder for folder in folders if any(path.startswith(folder) for path in covered)}
    opened = {folder for folder in folders if folder.count("/") <= 3 and read(folder)}
    assert opened == {folder for folder in leading if folder.count("/") <= 3}


@pytest.mark.parametrize("policies, request_path, expected", DOTS_AND_TILDES)
def test_dots_and_tildes_are_part_of_the_name(policies, request_path, expected):
    """AC-5. A dot or ~ is a character in the name: .. never climbs and ~ is no home directory."""
    assert allowed(policies, request_path) is expected


@pytest.mark.parametrize("policies, request_path, expected", TEXT)
def test_names_are_compared_as_written(policies, request_path, expected):
    """AC-5. Names match exactly as written: spaces, case, letters and punctuation."""
    assert allowed(policies, request_path) is expected


@pytest.mark.parametrize("character", PATTERN_CHARACTERS)
def test_a_character_in_a_path_without_a_star_means_itself(character):
    """AC-5. Without "*", a path is compared exactly, whatever characters it contains."""
    policy = f"bucket/a{character}b.txt"
    assert allowed([policy], policy)
    assert not allowed([policy], "bucket/aXb.txt")
    assert not allowed([policy], "bucket/ab.txt")


@pytest.mark.parametrize("policy_action, request_action, expected", ACTIONS)
def test_an_action_covers_only_itself_or_everything(policy_action, request_action, expected):
    """AC-3. A permission for one action allows only that action, or every action if it is *."""
    assert allowed(["bucket/a.txt"], "bucket/a.txt", request_action, policy_action) is expected


@pytest.mark.parametrize("policies, request_path, expected", FOLDER_ITSELF)
def test_a_folder_on_its_own_covers_the_folder_and_nothing_in_it(policies, request_path, expected):
    assert allowed(policies, request_path) is expected
