# backend/tests/test_policy_matcher.py
"""
What a policy path covers

A policy path is a file ("bucket/folder/file.txt"), a folder and everything in it ("bucket/folder/*"),
"*" for everything on the storage instance, or a glob pattern: any other path with a "*", where "*"
is any run of characters within one folder or file name, "**" any number of folders, "?" one
character and "[...]" one of the characters listed. A path without "*" is compared exactly as
written. A path the create-policy endpoint refuses can't exist, so it grants nothing.

Each table is (policies, request, expected), one per kind of policy or request; the ids say what each
row checks. Requests are decided as the storage routes decide them (validate_policy), and the file
tree's check (get_allowed_actions) must agree on every row.

Verifies: AC-5, AC-6 (patterns), AC-1 (only the folders leading to a grant can be browsed), AC-3 (actions)
"""

import itertools

import pytest

from core.services.policies.models import Policy
from policy_check import INSTANCE, USER, allowed, manager, tree_allowed

BY_FIRST_STAR = pytest.mark.xfail(strict=True, reason="a folder under a pattern is judged by the text before "
                                 "the pattern's first '*', or as a file would be")


def by_first_star(*values, **kwargs):
    """A row that needs folders judged by what a pattern can cover under them."""
    return pytest.param(*values, **kwargs, marks=BY_FIRST_STAR)


POLICY_SHAPES = [
    pytest.param(["bucket/a.txt"], "bucket/a.txt", True, id="a file covers itself"),
    pytest.param(["bucket/f/*"], "bucket/f/a.txt", True, id="a folder covers what is inside"),
    pytest.param(["*"], "other-bucket/x.txt", True, id="everything covers any bucket"),
    pytest.param(["bucket"], "bucket/a.txt", False, id="a bare bucket name covers nothing inside"),
    pytest.param(["bucket/f"], "bucket/f/a.txt", False, id="a folder without /* covers nothing inside"),
    pytest.param(["bucket/f/"], "bucket/f/a.txt", False, id="a folder ending in / covers nothing inside"),
    pytest.param(["bucket/a/b/c/"], "bucket/a/b/c/d.txt", False, id="nested folders, no file: nothing"),
    pytest.param(["bucket/**"], "bucket/a/b.txt", False, id="a double star at the end is refused"),
    pytest.param(["*/a.txt"], "bucket/a.txt", False, id="a star in the bucket is refused"),
    pytest.param([""], "bucket/a.txt", False, id="an empty policy covers nothing"),
    pytest.param(["   "], "bucket/a.txt", False, id="a policy of spaces covers nothing"),
    pytest.param(["bucket/f/.*"], "bucket/f/a.txt", False, id="the old form of a folder is refused"),
    pytest.param(["bucket/f/.*"], "bucket/f/.hidden", False, id="the old form grants no hidden file either"),
    pytest.param([".*"], "bucket/a.txt", False, id="the old form of everything is refused"),
]

PATTERNS = [
    pytest.param(["bucket/f/*.nii"], "bucket/f/x.nii", True, id="an ending in a folder"),
    pytest.param(["bucket/f/*.nii"], "bucket/f/a/x.nii", False, id="an ending, not in subfolders"),
    pytest.param(["bucket/f/*.nii"], "bucket/f/x.txt", False, id="another ending"),
    pytest.param(["bucket/f/*.nii"], "bucket/f/x.nii.gz", False, id="a longer name ending otherwise"),
    pytest.param(["bucket/f/*.nii"], "bucket/f/.x.nii", False, id="a star skips hidden files"),
    pytest.param(["bucket/f/**/*.nii"], "bucket/f/x.nii", True, id="any depth: directly in the folder"),
    pytest.param(["bucket/f/**/*.nii"], "bucket/f/a/x.nii", True, id="any depth: one folder down"),
    pytest.param(["bucket/f/**/*.nii"], "bucket/f/a/b/c/x.nii", True, id="any depth: three folders down"),
    pytest.param(["bucket/f/**/*.nii"], "bucket/f/a/b/x.txt", False, id="any depth: another ending"),
    pytest.param(["s/sub-*/anat/*"], "s/sub-01/anat/x.nii", True, id="a subfolder of every participant"),
    pytest.param(["s/sub-*/anat/*"], "s/sub-01/func/x.nii", False, id="another subfolder of a participant"),
    pytest.param(["s/sub-*/anat/*"], "s/sub-01/anat/a/x.nii", False, id="a star in the last part stays in it"),
    pytest.param(["bucket/*/s.txt"], "bucket/x/s.txt", True, id="a star as a whole folder"),
    pytest.param(["bucket/*/s.txt"], "bucket/x/y/s.txt", False, id="a star as one folder, not two"),
    pytest.param(["bucket/a*b.txt"], "bucket/aXYZb.txt", True, id="a star inside a name"),
    pytest.param(["bucket/study*"], "bucket/study-1.txt", True, id="a star ending a name"),
    pytest.param(["bucket/study*"], "bucket/study-secret/x.txt", False, id="a star stays in one folder"),
    pytest.param(["bucket/f/a?*.txt"], "bucket/f/a1.txt", True, id="a ? is one character"),
    pytest.param(["bucket/f/a?*.txt"], "bucket/f/a.txt", False, id="a ? is not optional"),
    pytest.param(["bucket/f/scan[12]*"], "bucket/f/scan2.nii", True, id="brackets list characters"),
    pytest.param(["bucket/f/scan[12]*"], "bucket/f/scan3.nii", False, id="a character not listed"),
    pytest.param(["bucket/f/*.NII"], "bucket/f/x.nii", False, id="case in a pattern"),
    pytest.param(["bucket/f/*,x"], "bucket/f/a,x", False, id="a comma is refused, in a pattern too"),
]

REQUEST_PLACES = [
    pytest.param(["bucket/f/*"], "bucket/f/a/b/c/d/e.txt", True, id="deep inside a granted folder"),
    pytest.param(["bucket/*"], "bucket/top.txt", True, id="at the top of a granted bucket"),
    pytest.param(["bucket/f/*"], "bucket/f/", True, id="the granted folder itself"),
    pytest.param(["bucket/f/*"], "bucket/f/empty/", True, id="an empty folder inside a granted folder"),
    pytest.param(["bucket/a/b/c.txt"], "bucket/a/", True, id="a folder above a granted file, to browse"),
    pytest.param(["bucket/a/b/c.txt"], "bucket/x/", False, id="a sibling of the path to a granted file"),
    pytest.param(["bucket/a.txt"], "bucket/a.txt/b", False, id="a path under a granted file"),
    pytest.param(["bucket/a.txt"], "bucket/a.txt.secret", False, id="a longer name that starts the same"),
    pytest.param(["bucket/a.txt.secret"], "bucket/a.txt", False, id="a shorter name that starts the same"),
    pytest.param(["bucket/fold"], "bucket/folder/x.txt", False, id="a folder whose name starts the same"),
    pytest.param(["bucket/f/*"], "bucket/f-old/x.txt", False, id="a folder starting the same"),
    pytest.param(["bucket/*"], "bucket2/x.txt", False, id="a bucket starting with a granted one's name"),
    pytest.param(["b1/f/*"], "b2/f/x.txt", False, id="the same folder in another bucket"),
    pytest.param(["bucket/f/*"], "/bucket/f/x.txt", False, id="a request with a leading /"),
    pytest.param(["bucket//f/*"], "bucket/f/x.txt", False, id="a policy with // names another folder"),
]

# Browsing: a folder request ("bucket/folder/") is allowed exactly when the folder leads to something a
# policy covers (AC-1). Under a pattern, that is a folder matching the pattern's parts down to its depth.
FOLDERS_TO_PATTERNS = [
    pytest.param(["s/sub-*/anat/*"], "s/", True, id="the folder a pattern starts in"),
    pytest.param(["s/sub-*/anat/*"], "s/sub-01/", True, id="a folder matching a star"),
    pytest.param(["s/sub-*/anat/*"], "s/sub-01/anat/", True, id="the folder the matches are in"),
    pytest.param(["s/sub-*/anat/*"], "s/derivatives/", False, id="a folder the pattern can't reach"),
    pytest.param(["s/sub-*/anat/*"], "other/", False, id="another bucket"),
    pytest.param(["bucket/f/*.nii"], "bucket/f/", True, id="the folder of an ending"),
    pytest.param(["bucket/f/**/*.nii"], "bucket/f/a/b/", True, id="a subfolder, at any depth"),
    pytest.param(["bucket/f/*.nii"], "bucket/fx/", False, id="a folder whose name starts the same"),
    by_first_star(["s/sub-*/anat/*"], "s/sub-01/func/", False, id="a sibling the pattern skips"),
    by_first_star(["s/sub-*/anat/*"], "s/sub-01/anat/deeper/", False, id="a folder below the pattern's files"),
    by_first_star(["bucket/f/*.nii"], "bucket/f/a/", False, id="a subfolder an ending skips"),
    by_first_star(["bucket/*.csv"], "bucket/any/", False, id="no folder, for a pattern on the bucket's own files"),
    by_first_star(["bucket/study*"], "bucket/study-1/", False, id="a folder named like a file the pattern covers"),
    by_first_star(["s/sub-[0-9][0-9]/anat/*.nii"], "s/sub-01/anat/", True, id="brackets before the first star"),
    by_first_star(["bucket/?/*.txt"], "bucket/a/", True, id="a ? before the first star"),
    pytest.param(["bucket/f/**/x/*.nii"], "bucket/f/x/", True, id="any depth, taking no folders"),
    by_first_star(["bucket/f/**/*.nii"], "bucket/f/.hidden/", False, id="a hidden folder under any depth"),
]

# A small tree for the property below: hidden names, a folder and a file with the same name
TREE_FOLDERS = ["sub-01", "anat", "f", "x", ".h"]
TREE_FILES = ["x.nii", "a.txt", ".x.nii", "s.csv", "sub-01"]
LEADS_TO = [
    "b/f/.h/*.nii", "b/f/*", "b/f/x/a.txt", "*",
    by_first_star("b/*/x.nii"), by_first_star("b/sub*"), by_first_star("b/sub-*/anat/*"), by_first_star("b/f/*.nii"),
    by_first_star("b/*.csv"), by_first_star("b/f/**/*.nii"), by_first_star("b/**/x/*.nii"),
    by_first_star("b/sub-[0-9][0-9]/*/a.txt"), by_first_star("b/?/*.txt"),
]

DOTS_AND_TILDES = [
    pytest.param(["bucket/f/*"], "bucket/f/.hidden", True, id="a hidden file inside a granted folder"),
    pytest.param(["bucket/.hidden"], "bucket/.hidden", True, id="a hidden file grant covers itself"),
    pytest.param(["bucket/.hidden"], "bucket/xhidden", False, id="a leading dot is a dot"),
    pytest.param(["bucket/a.txt"], "bucket/aXtxt", False, id="a dot inside a name is a dot"),
    pytest.param(["bucket/a..txt"], "bucket/a..txt", True, id="two dots inside a name"),
    pytest.param(["bucket/f/*"], "bucket/f/..hidden/x.txt", True, id="a folder named ..hidden"),
    pytest.param(["bucket/f/..."], "bucket/f/...", True, id="a name of three dots covers itself"),
    pytest.param(["bucket/f/..."], "bucket/f/abc", False, id="a name of three dots is not a pattern"),
    pytest.param(["bucket/f/*"], "bucket/f/../secret.txt", False, id="a .. in a request climbs nothing"),
    pytest.param(["bucket/f/*"], "bucket/f/../../b2/x.txt", False, id="a .. cannot reach another bucket"),
    pytest.param(["bucket/f/*"], "bucket/f/~/../../x.txt", False, id="a ~ then .. climbs nothing"),
    pytest.param(["bucket/f/../*"], "bucket/secret.txt", False, id="a .. in a folder policy names nothing"),
    pytest.param(["bucket/f/../a.txt"], "bucket/a.txt", False, id="a .. in a file policy names nothing"),
    pytest.param(["bucket/~/a.txt"], "bucket/~/a.txt", True, id="a folder named ~"),
    pytest.param(["bucket/f/*"], "bucket/f/~backup.txt", True, id="a name starting with ~"),
    pytest.param(["bucket/~/*"], "bucket/other/a.txt", False, id="~ is not a home directory"),
    pytest.param(["bucket/~alice/*"], "bucket/~bob/a.txt", False, id="~alice is not ~bob"),
    pytest.param(["bucket/f/*"], "~/a.txt", False, id="a request starting with ~"),
]

TEXT = [
    pytest.param(["bucket/my file.txt"], "bucket/my file.txt", True, id="a space inside a name"),
    pytest.param(["bucket/my file.txt"], "bucket/myfile.txt", False, id="a space is not optional"),
    pytest.param(["bucket/a.txt"], "bucket/a.txt ", False, id="a trailing space in a request"),
    pytest.param(["bucket/a.txt "], "bucket/a.txt", False, id="a trailing space in a policy"),
    pytest.param(["bucket/Shared/a.txt"], "bucket/shared/a.txt", False, id="case in a policy"),
    pytest.param(["bucket/shared/*"], "bucket/SHARED/a.txt", False, id="case in a request"),
    pytest.param(["bucket/a.txt"], "BUCKET/a.txt", False, id="case in a bucket name"),
    pytest.param(["bucket/données/*"], "bucket/données/x.txt", True, id="accented letters"),
    pytest.param(["bucket/研究/*"], "bucket/研究/x.txt", True, id="non-Latin letters"),
    pytest.param(["bucket/f/*"], "bucket/f%2Fx.txt", False, id="an encoded / is not a /"),
    pytest.param(["bucket/f/*"], "bucket/f/a,b.txt", True, id="a comma inside a granted folder"),
    pytest.param(["bucket/f/*"], "bucket/f/a\tb.txt", True, id="a tab inside a granted folder"),
    pytest.param(["bucket/f/*"], "bucket/f/a[b.bin", True, id="an open bracket in a granted folder"),
    pytest.param(["bucket/scan (1).nii"], "bucket/scan (1).nii", True, id="matched brackets in a file"),
    pytest.param(["bucket/scan[1].nii"], "bucket/scan[1].nii", True, id="square brackets in a file"),
    pytest.param(["bucket/scan[1].nii"], "bucket/scan1.nii", False, id="brackets without a star mean themselves"),
    pytest.param(["bucket/ok.txt"], "bucket/a[b.bin", False, id="a bracket does not break another grant"),
    pytest.param(["bucket/(a|b).txt"], "bucket/a.txt", False, id="a group is not a pattern"),
    pytest.param(["bucket/a.txt|bucket/s.txt"], "bucket/s.txt", False, id="a bar does not join two paths"),
    pytest.param(["bucket/a.txt"], "bucket/*", False, id="a star in a request is not a wildcard"),
    pytest.param(["bucket/shared/a.txt"], "bucket/sha*", False, id="a star ending a request"),
]

# In a path without "*", every character means itself, including those patterns use
PATTERN_CHARACTERS = [
    pytest.param(character, id=repr(character))
    for character in ".?+{}|^$\\"
]

ACTIONS = [
    pytest.param("read", "read", True, id="the same action"),
    pytest.param("*", "write", True, id="every action covers write"),
    pytest.param("write", "read", False, id="another action"),
    pytest.param("read", "readwrite", False, id="an action is a whole word"),
    pytest.param("r", "read", False, id="part of an action is not the action"),
    pytest.param("read", "READ", False, id="case in an action"),
    pytest.param(".*", "write", False, id="a pattern is not every action"),
    pytest.param("read|write", "write", False, id="a bar does not join two actions"),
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


EVERY_PATH_ROW = [
    pytest.param(*case.values, id=f"{name}: {case.id}")
    for name, table in [("shapes", POLICY_SHAPES), ("patterns", PATTERNS), ("places", REQUEST_PLACES),
                        ("browsing", FOLDERS_TO_PATTERNS), ("dots", DOTS_AND_TILDES), ("text", TEXT)]
    for case in table
]


@pytest.mark.parametrize("policies, request_path, expected", EVERY_PATH_ROW)
def test_the_file_tree_decides_as_the_storage_routes_do(policies, request_path, expected):
    """AC-1, AC-3. The file tree's check (get_allowed_actions) gives the storage routes' answer."""
    assert tree_allowed(policies, request_path) is allowed(policies, request_path)
