# backend/tests/access_control/rules/test_policy_matcher.py
"""
What a policy path covers

A policy path is matched, as a glob, against the whole path of a file or folder. "*" is any run of
characters inside one name, hidden names included, never a "/"; "**" is any number of folders, written
as a whole part of the path; "?" is one character and "[...]" one of the characters listed, in every
path. So "bucket/folder/*" is what is directly in a folder, "bucket/folder/**" a folder at any depth,
"**" everything, and a path with none of these characters is compared exactly as written. A permission
reaches only the depth it is written to: a subfolder matched by name is shown, and nothing inside it is
granted. A path the create-policy endpoint refuses can't exist, so it grants nothing.

Each table is (policies, request, expected), one per kind of policy or request; the ids say what each
row checks. A request is decided in "operate" mode, to act on it, unless the table is about browsing
("navigate"); the file tree's check (get_allowed_actions) must agree with "navigate" every time
(allowed() in policy_check.py).

Verifies: AC-5, AC-6 (patterns), AC-1 (only the folders leading to a grant can be browsed), AC-2 (acting on
a folder)
"""

import itertools

import pytest

from core.services.policies.models import Policy
from access_control.policy_check import INSTANCE, USER, allowed, manager


POLICY_SHAPES = [
    pytest.param(["bucket/a.txt"], "bucket/a.txt", True, id="a file covers itself"),
    pytest.param(["bucket/f/*"], "bucket/f/a.txt", True, id="one star covers what is directly in a folder"),
    pytest.param(["/bucket/f/*"], "bucket/f/a.txt", True, id="written with a leading /, it covers the same"),
    pytest.param(["bucket/f/*"], "bucket/f/a/b.txt", False, id="one star reaches one level"),
    pytest.param(["bucket/f/**"], "bucket/f/a/b.txt", True, id="two stars reach any depth"),
    pytest.param(["**"], "other-bucket/x/y.txt", True, id="two stars alone cover everything"),
    pytest.param(["*"], "other-bucket/x.txt", False, id="one star alone is refused"),
    pytest.param(["bucket/f"], "bucket/f/a.txt", False, id="a folder without /* covers nothing inside"),
    pytest.param(["*/a.txt"], "bucket/a.txt", False, id="a star in the bucket is refused"),
    pytest.param(["bucket/f/.*"], "bucket/f/.hidden", False, id="the old form grants no hidden file either"),
]

PATTERNS = [
    pytest.param(["bucket/f/*.nii"], "bucket/f/x.nii", True, id="an ending in a folder"),
    pytest.param(["bucket/f/*.nii"], "bucket/f/a/x.nii", False, id="an ending, not in subfolders"),
    pytest.param(["bucket/f/*.nii"], "bucket/f/x.txt", False, id="another ending"),
    pytest.param(["bucket/f/*.nii"], "bucket/f/.x.nii", True, id="a star matches hidden names"),
    pytest.param(["bucket/f/**/*.nii"], "bucket/f/x.nii", True, id="any depth: directly in the folder"),
    pytest.param(["bucket/f/**/*.nii"], "bucket/f/a/b/c/x.nii", True, id="any depth: three folders down"),
    pytest.param(["bucket/f/**/*.nii"], "bucket/f/.h/x.nii", True, id="any depth: through a hidden folder"),
    pytest.param(["s/sub-*/**"], "s/sub-01/a/b/x.nii", True, id="folders chosen by name, at any depth"),
    pytest.param(["s/sub-*/**"], "s/other/x.nii", False, id="a folder the name doesn't match"),
    pytest.param(["s/sub-*/anat/*"], "s/sub-01/anat/x.nii", True, id="a subfolder of every participant"),
    pytest.param(["s/sub-*/anat/*"], "s/sub-01/func/x.nii", False, id="another subfolder of a participant"),
    pytest.param(["s/sub-*/anat/*"], "s/sub-01/anat/a/x.nii", False, id="a star in the last part stays in it"),
    pytest.param(["bucket/study*"], "bucket/study-secret/x.txt", False, id="a star stays in one folder"),
    pytest.param(["bucket/f/a?*.txt"], "bucket/f/a1.txt", True, id="a ? is one character"),
    pytest.param(["bucket/f/scan[12]*"], "bucket/f/scan2.nii", True, id="brackets list characters"),
    pytest.param(["bucket/f/scan[12]*"], "bucket/f/scan3.nii", False, id="a character not listed"),
    pytest.param(["bucket/f/x?.nii"], "bucket/f/x1.nii", True, id="a ? is one character without a star too"),
    pytest.param(["bucket/f/x?.nii"], "bucket/f/x12.nii", False, id="a ? is only one character"),
    pytest.param(["bucket/f/x[12].nii"], "bucket/f/x1.nii", True, id="brackets list characters without a star too"),
    pytest.param(["bucket/f/x[12].nii"], "bucket/f/x3.nii", False, id="a character not listed, without a star"),
    pytest.param(["bucket/f/*.nii"], "bucket//f/x.nii", False, id="a doubled slash names another path"),
    pytest.param(["bucket/f/*.nii"], "bucket/f//x.nii", False, id="a doubled slash in the folder"),
    pytest.param(["bucket/f/x{1..3}*.nii"], "bucket/f/x1a.nii", False, id="braces are not alternatives"),
    pytest.param(["bucket/f/x{1..3}*.nii"], "bucket/f/x{1..3}a.nii", True, id="braces mean themselves"),
]

REQUEST_PLACES = [
    pytest.param(["bucket/f/**"], "bucket/f/a/b/c/d/e.txt", True, id="deep inside a folder at any depth"),
    pytest.param(["bucket/f/*"], "bucket/f/a/b/c/d/e.txt", False, id="deep inside, one star reaches one level"),
    pytest.param(["bucket/a.txt"], "bucket/a.txt/b", False, id="a path under a granted file"),
    pytest.param(["bucket/a.txt"], "bucket/a.txt.secret", False, id="a longer name that starts the same"),
    pytest.param(["bucket/f/*"], "bucket/f-old/x.txt", False, id="a folder starting the same"),
]

# Browsing: a folder request ("bucket/folder/") is allowed when the folder leads to something a policy
# covers, or when the policy matches the folder itself (AC-1). Under a pattern, a folder leads to it when it
# matches the pattern's parts down to its depth. A file is never on the way to anything.
BROWSE = [
    pytest.param(["bucket/f/*"], "bucket/f/", True, id="the folder one star is written in"),
    pytest.param(["bucket/f/*"], "bucket/f/a/", True, id="a subfolder one star matches by name is shown"),
    pytest.param(["bucket/f/*"], "bucket/f/a/c/", False, id="nothing inside a subfolder matched by name"),
    pytest.param(["bucket/f/**"], "bucket/f/a/b/", True, id="a folder at any depth under two stars"),
    pytest.param(["bucket/a/b/c.txt"], "bucket/a/", True, id="a folder above a granted file"),
    pytest.param(["bucket/a/b/c.txt"], "bucket/x/", False, id="a sibling of the path to a granted file"),
    pytest.param(["bucket/scan.nii.gz"], "bucket/scan.nii", False, id="a file named as a granted file begins"),
    pytest.param(["s/sub-*/anat/*"], "s/sub-01/", True, id="a folder matching a star"),
    pytest.param(["bucket/f/**/*.nii"], "bucket/f/a/b/", True, id="a subfolder, at any depth"),
    pytest.param(["s/sub-*/anat/*"], "s/sub-01/func/", False, id="a sibling the pattern skips"),
    pytest.param(["bucket/*.csv"], "bucket/any/", False, id="no folder, for a pattern on the bucket's own files"),
    pytest.param(["bucket/study*"], "bucket/study-1/", True, id="a folder the pattern matches by name is shown"),
    pytest.param(["bucket/f/*.nii"], "bucket/f/a.nii/", True, id="a folder with the pattern's ending is shown"),
    pytest.param(["s/sub-[0-9][0-9]/anat/*.nii"], "s/sub-01/anat/", True, id="brackets before the first star"),
    pytest.param(["bucket/f/**/*.nii"], "bucket/f/.hidden/", True, id="a hidden folder under any depth"),
]

# Acting on a folder (deleting it, uploading into it) acts on everything in it, so a policy allows it only
# for a folder whose whole contents it covers (AC-2)
ONE_STAR_SUBFOLDER = pytest.mark.xfail(
    strict=True, reason="a pattern for the files in a folder also matches a subfolder by name, and acting on "
    "that subfolder acts on everything in it")
ACT = [
    pytest.param(["bucket/f/**"], "bucket/f/", True, id="the folder two stars are written in"),
    pytest.param(["bucket/f/**"], "bucket/f/a/b/", True, id="a folder at any depth under two stars"),
    pytest.param(["**"], "bucket/f/", True, id="any folder, under everything"),
    pytest.param(["bucket/f/*"], "bucket/f/", False, id="not the folder one star is written in"),
    pytest.param(["bucket/a/b/c.txt"], "bucket/a/", False, id="not a folder above a granted file"),
    pytest.param(["s/sub-*/anat/*"], "s/sub-01/", False, id="not a folder on the way to a pattern"),
    pytest.param(["bucket/f/*"], "bucket/f/a/", False, id="not a subfolder one star matches by name",
                 marks=ONE_STAR_SUBFOLDER),
    pytest.param(["bucket/study*"], "bucket/study-1/", False, id="not a folder a pattern matches by name",
                 marks=ONE_STAR_SUBFOLDER),
    pytest.param(["bucket/f/*.nii"], "bucket/f/a.nii/", False, id="not a folder with the pattern's ending",
                 marks=ONE_STAR_SUBFOLDER),
]

# A small tree for the property below: hidden names, a folder and a file with the same name
TREE_FOLDERS = ["sub-01", "anat", "f", "x", ".h"]
TREE_FILES = ["x.nii", "a.txt", ".x.nii", "s.csv", "sub-01"]
LEADS_TO = [
    "b/f/*",
    "b/*",
    "b/f/**",
    "b/sub-*/anat/*",
    "b/sub-[0-9][0-9]/*/a.txt",
    "b/f/**/*.nii",
    "b/*.csv",
]
# Policies that grant some folder in the tree above by name without covering everything in it
GRANTS_A_SUBFOLDER_BY_NAME = {"b/f/*", "b/*", "b/sub-*/anat/*"}

DOTS_AND_TILDES = [
    pytest.param(["bucket/f/*"], "bucket/f/.hidden", True, id="a hidden file inside a granted folder"),
    pytest.param(["bucket/a.txt"], "bucket/aXtxt", False, id="a dot inside a name is a dot"),
    pytest.param(["bucket/f/*"], "bucket/f/../secret.txt", False, id="a .. in a request climbs nothing"),
    pytest.param(["bucket/f/../*"], "bucket/secret.txt", False, id="a .. in a folder policy names nothing"),
    pytest.param(["bucket/f/.?/**"], "bucket/f/../secret.txt", False, id="a pattern matching .. climbs nothing"),
    pytest.param(["bucket/f/.[.]/*"], "bucket/f/../secret.txt", False, id="brackets matching .. climb nothing"),
    pytest.param(["bucket/f/?/*"], "bucket/f/./secret.txt", False, id="a pattern matching . names nothing"),
    pytest.param(["bucket/~/*"], "bucket/other/a.txt", False, id="~ is not a home directory"),
]

TEXT = [
    pytest.param(["bucket/my file.txt"], "bucket/my file.txt", True, id="a space inside a name"),
    pytest.param(["bucket/a.txt"], "bucket/a.txt ", False, id="a trailing space in a request"),
    pytest.param(["bucket/Shared/a.txt"], "bucket/shared/a.txt", False, id="case in a policy"),
    pytest.param(["bucket/f/*"], "bucket/f/a[b.bin", True, id="an open bracket in a granted folder"),
    pytest.param(["bucket/scan (1).nii"], "bucket/scan (1).nii", True, id="matched brackets in a file"),
    pytest.param(["bucket/scan[1].nii"], "bucket/scan1.nii", True, id="brackets list characters without a star"),
    pytest.param(["bucket/ok.txt"], "bucket/a[b.bin", False, id="a bracket does not break another grant"),
    pytest.param(["bucket/a.txt"], "bucket/*", False, id="a star in a request is not a wildcard"),
]

# In a path without "*", "?" or "[", every other character means itself, including those regular
# expressions use
PATTERN_CHARACTERS = [
    pytest.param(character, id=repr(character))
    for character in ".|+^${}"
]

@pytest.mark.parametrize("policies, request_path, expected", POLICY_SHAPES)
def test_a_policy_of_each_shape_covers_exactly_what_it_names(policies, request_path, expected):
    """AC-5. A file, what is directly in a folder (/*), a folder at any depth (/**), or everything (**)."""
    assert allowed(policies, request_path) is expected


@pytest.mark.parametrize("policies, request_path, expected", PATTERNS)
def test_a_pattern_covers_the_files_it_matches(policies, request_path, expected):
    """AC-5, AC-6. A glob pattern covers exactly the paths it matches, including files added later."""
    assert allowed(policies, request_path) is expected


@pytest.mark.parametrize("policies, request_path, expected", REQUEST_PLACES)
def test_a_request_is_judged_by_where_it_sits_in_the_tree(policies, request_path, expected):
    """AC-5. Covered to the depth the grant is written to, and nothing that only starts the same."""
    assert allowed(policies, request_path) is expected


@pytest.mark.parametrize("policies, folder, expected", BROWSE)
def test_the_folders_leading_to_a_grant_can_be_browsed(policies, folder, expected):
    """AC-1. A user can open the folders on the way to what a policy covers, and those it names."""
    assert allowed(policies, folder, "navigate") is expected


@pytest.mark.parametrize("policies, folder, expected", ACT)
def test_a_folder_can_be_acted_on_only_under_a_policy_covering_all_of_it(policies, folder, expected):
    """AC-2. Deleting or uploading into a folder acts on everything in it."""
    assert allowed(policies, folder) is expected


@pytest.mark.parametrize("policy", LEADS_TO)
def test_a_folder_is_opened_exactly_when_it_leads_to_something_covered_or_is_named(policy):
    """AC-1, over every folder up to two deep in a small tree: opened when a file under it is covered, or
    when the policy names the folder itself (the same path, read as a file, would be covered)."""
    policies = manager([policy])

    def read(path, mode="operate"):
        return policies.validate_policy(Policy(user_uuid=USER, instance_uuid=INSTANCE, resource=path, action="read"),
                                        mode)

    folders = ["b/"]
    for depth in (1, 2, 3):
        folders += ["b/" + "/".join(names) + "/" for names in itertools.product(TREE_FOLDERS, repeat=depth)]
    covered = [folder + name for folder in folders for name in TREE_FILES if read(folder + name)]
    assert covered, "the tree holds nothing this policy covers"
    leading = {folder for folder in folders if any(path.startswith(folder) for path in covered)}
    named = {folder for folder in folders if read(folder[:-1])}
    opened = {folder for folder in folders if folder.count("/") <= 3 and read(folder, "navigate")}
    assert opened == {folder for folder in leading | named if folder.count("/") <= 3}


@pytest.mark.parametrize("policy", [
    pytest.param(policy, marks=ONE_STAR_SUBFOLDER if policy in GRANTS_A_SUBFOLDER_BY_NAME else ())
    for policy in LEADS_TO + ["b/sub-*/**"]
])
def test_a_folder_is_acted_on_only_when_everything_in_it_is_covered(policy):
    """AC-2, over every folder up to three deep in a small tree: a policy that allows acting on a folder
    covers every file under it."""
    policies = manager([policy])

    def read(path):
        return policies.validate_policy(Policy(user_uuid=USER, instance_uuid=INSTANCE, resource=path, action="read"))

    folders = ["b/"]
    for depth in (1, 2, 3):
        folders += ["b/" + "/".join(names) + "/" for names in itertools.product(TREE_FOLDERS, repeat=depth)]
    assert any(read(folder + name) for folder in folders for name in TREE_FILES), \
        "the tree holds nothing this policy covers"
    for folder in (folder for folder in folders if read(folder)):
        below = [inner + name for inner in folders if inner.startswith(folder) for name in TREE_FILES]
        assert all(read(path) for path in below), f"{folder} can be acted on, not everything in it"


@pytest.mark.parametrize("policies, request_path, expected", DOTS_AND_TILDES)
def test_dots_and_tildes_are_part_of_the_name(policies, request_path, expected):
    """AC-5. A dot or ~ is a character in the name: .. never climbs and ~ is no home directory."""
    assert allowed(policies, request_path) is expected


@pytest.mark.parametrize("policies, request_path, expected", TEXT)
def test_names_are_compared_as_written(policies, request_path, expected):
    """AC-5. Names match exactly as written: spaces, case, letters and punctuation."""
    assert allowed(policies, request_path) is expected


@pytest.mark.parametrize("character", PATTERN_CHARACTERS)
def test_a_character_glob_gives_no_meaning_means_itself(character):
    """AC-5. Without "*", "?" or "[", a path is compared exactly, whatever other characters it contains."""
    policy = f"bucket/a{character}b.txt"
    assert allowed([policy], policy)
    assert not allowed([policy], "bucket/aXb.txt")
    assert not allowed([policy], "bucket/ab.txt")


# A policy's action names one action, or every action with "*"; nothing else is special
ACTIONS = [
    pytest.param("read", "read", True, id="the action the policy names"),
    pytest.param("read", "write", False, id="another action"),
    pytest.param("*", "delete", True, id="a star is every action"),
    pytest.param("rea", "read", False, id="the start of an action is not the action"),
    pytest.param("read|write", "read", False, id="a bar means itself"),
    pytest.param(".*", "read", False, id="a regular expression means itself"),
    pytest.param("admin", "read", False, id="admin is its own action"),
]


@pytest.mark.parametrize("policy_action, action, expected", ACTIONS)
def test_a_policy_grants_only_the_action_it_names(policy_action, action, expected):
    assert allowed(["bucket/f/**"], "bucket/f/a.nii", action=action, policy_action=policy_action) is expected
