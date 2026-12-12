# Design decision log

Every design choice, one entry each, with a fixed anchor the decision registry links to. Each says
who decided it and when (or that it's open or proposed), which requirements it serves, and where it's
built: `posix/base` and other merged branches, or `posix/scout` for work scouted ahead of what
leadership has prioritized. Longer write-ups these entries replace are in the repository's history.

### <a id="ds-literal-paths"></a>DS-literal-paths. Literal policy paths, one decision layer

Decided by Patrick, 2026-10-01. The access-control bugs (INN-289, INN-291, INN-292, INN-293) are fixed
by a redesign rather than patches: policy paths are literal (no character in them is a pattern), and
every access decision goes through one layer (`Checker` in `backend/core/services/policies/rules.py`).
It supersedes the regular-expression validation of policies. Built in `bug/INN-297-decision-layer`.
Its literal-path half is superseded by [DS-path-patterns](#ds-path-patterns) (2026-12-03).

### <a id="ds-path-patterns"></a>DS-path-patterns. Policy paths with keyMatch and glob

*Revised on 2026-12-11 by [DS-path-stars](#ds-path-stars): `folder/*` no longer means the folder at
any depth, and `*` on its own no longer means everything. The rest of this section describes the code
as built on `fix/INN-297-literal-paths`.*

Decided by Patrick, Ishan and Alireza (INN-297, 2026-11-26); built on Casbin's own matching functions
(Patrick, 2026-12-04). A policy path is a file, a folder and everything in it
(`bucket/folder/*`), `*` for everything, or a glob pattern: a file ending (`folder/*.nii`, or
`folder/**/*.nii` at any depth) or the same subfolder in every participant (`study/sub-*/anat/*`).
Casbin's enforcer stays (Patrick, 2026-12-03, over a decision layer of our own).

One definition says what a policy path covers: `covers()` in `core/utils/policy_paths.py`, which
`model.conf`'s matcher calls and the file tree calls too (Patrick, 2026-12-04). A policy path names a
set of paths; a file request names itself and a folder request everything that could be under it; the
request is allowed when the two share a path. So a folder can be browsed exactly when it leads to
something the policy covers ([AC-1](../requirements/access-control.md#ac-1)). Inside, a path with a
`*` other than a final `/*` goes to Casbin's `globMatch` and every other path to its `keyMatch`, which
a pattern can't go through because it reads everything before the first `*` as a prefix; a folder leads
to a pattern's files when it matches the pattern cut short of its last part. The built-in functions
alone couldn't ask that: a first version judged a folder by the text before the pattern's first `*`,
which opened every folder inside that text (a whole bucket for `bucket/*.csv`) and missed folders when
`?` or `[…]` came first. `covers()` is registered with the enforcer by `CasbinPolicyManager`; an
enforcer built from `model.conf` without it raises on every check.

In a pattern, glob's own characters apply: `?` is one character and `[12]` one of those listed
(Patrick, 2026-12-04); a path without `*` is compared exactly, brackets and `?` included, so users
never escape anything ([AC-5](../requirements/access-control.md#ac-5)). `*` skips hidden files. A final
`/*` on its own covers any depth and hidden files; after another `*` it covers one level. The bucket is
always named in full; the old regular-expression forms (`folder/.*`, `.*`) are refused, since as
patterns they would cover only hidden files. `pycasbin` 2.8.0 is pinned in place of `casbin`: the two
install into one folder, and `casbin`'s `globMatch` reads `**` as `*`.
Because a pattern can cover only some of a folder's files, folder operations and folder listings check
each file ([AC-2](../requirements/access-control.md#ac-2), [AC-1](../requirements/access-control.md#ac-1));
those fixes (INN-293, INN-294) are part of the same MR. Create folder and ensure path still check
write once, on the parent folder. Rests on AC-5's revised wording, which awaits
Kelly's review; if paths stay literal, the save check refuses patterns again and the rest stands. Built
on `fix/INN-297-literal-paths` (!175: "fix(authz): patterns in policy paths, decided by Casbin's
keyMatch and globMatch", then "fix(authz): one definition of what a policy path covers, so only folders
leading to a grant can be browsed").

Scale: every check reads every policy on the server, everyone's, not only the user's (measured
2026-12-04, and again on the `covers()` matcher: unchanged). A denied storage check costs about 2.8 µs per policy (28 ms at 10,000), the file tree's
check about 0.8 µs per policy, as on `development` today. A pattern policy costs about 24 µs per check (`globMatch`) against about 0.35 µs for a file or folder
policy (`keyMatch`), while the patterns in use fit the 256 compiled patterns `globMatch` keeps; past that
each costs more (about 67 µs at 500 distinct patterns, 227 µs at 1,000). Through a whole check, 100 of a
user's own patterns cost the same as 100 folder policies; 1,000 make it about 270 ms against 46 ms. So
[AC-11](../requirements/access-control.md#ac-11)'s 1 ms per check holds up to about 350 policies on the
server, and a listing or folder operation costs its number of entries times that. A folder request
under a pattern costs one `globMatch` per cut of the pattern (three for `f/**/*.nii`: about 67 µs per own
pattern against 25 µs for a file request; through a whole check, 100 own patterns make a folder check
35 ms against 32 ms for a file check, 1,000 make it 363 ms against 259 ms). AC-11 is low priority.

### <a id="ds-path-stars"></a>DS-path-stars. One star stays inside a name, two stars go anywhere

Decided by Patrick (2026-12-11), over [DS-path-patterns](#ds-path-patterns) where the two differ. Not
built yet.

**Why.** Under DS-path-patterns a `*` reads two ways depending on where it sits: `folder/*` is the folder
at any depth (Casbin's `keyMatch`), while in `study/sub-*/*` the same final `*` is one name (glob). A
symbol's meaning must not depend on its position
([AC-5](../requirements/access-control.md#ac-5)). One symbol can't both stop at a `/` (as in
`study/sub-*/anat/*.nii`) and cross one (a folder at any depth), so there are two.

**The rule.** A policy path is matched against the whole path of a file or folder.

| Symbol | Meaning, wherever it appears |
| --- | --- |
| `*` | any characters inside one name, hidden names included; never a `/` |
| `**` | any number of folders, none included; written as a whole part of the path (between `/`, or last) |
| `?` | any one character inside a name |
| `[...]` | one of the characters listed, inside a name |

These are glob's meanings, matched by the glob library (Patrick, 2026-12-11). A `**` that isn't a whole
part (`folder/**.nii`) is refused when the policy is saved, with the reason, so no saved path holds a `**`
that means something else. `?` and `[...]` are special in every path, not only in one that has a `*`.

| To grant | Write |
| --- | --- |
| one file | `bucket/folder/file.nii` |
| what is directly in a folder | `bucket/folder/*` |
| a folder at any depth | `bucket/folder/**` |
| the `.nii` files directly in a folder | `bucket/folder/*.nii` |
| the `.nii` files in a folder at any depth | `bucket/folder/**/*.nii` |
| the same subfolder in every participant | `study/sub-*/anat/*.nii` |
| folders chosen by name, and everything in them | `study/sub-*/**` |
| everything on the storage instance | `**` |

A folder is shown when the policy matches the folder itself or when something the policy matches could
lie inside it ([AC-1](../requirements/access-control.md#ac-1)). A folder matched by name is shown even
when nothing inside it is granted: `bucket/folder/*` shows the subfolders of `folder` without giving
their contents.

**A permission reaches only the depth it is written to** (Patrick, 2026-12-11). Write on
`bucket/folder/*` allows anything directly in `folder`: creating a file or a subfolder there, replacing a
file there. It allows nothing inside a subfolder of `folder`, which is shown and no more; going deeper
takes `bucket/folder/**`, or `bucket/folder/*/*` and so on for each level.

This replaces the rule of 9 December 2026 for a permission naming a folder on its own (`bucket/a/`), under
which write allowed creating directly in that folder but never replacing a file there (Patrick,
2026-12-11). Creating directly in a folder is now write on `bucket/a/*`, which also allows replacing
what is there; no permission gives creating without replacing.

**What changes from DS-path-patterns.** `folder/*` goes from any depth to one level, and `*` on its own
from everything to top-level names; stored policies written that way are rewritten as `folder/**` and
`**`. A pattern's `*` now matches hidden names. A folder whose name matches a pattern is shown.

**Open, for the implementation.**

- How a file whose name contains `*`, `?` or `[` is granted on its own (AC-5). Set aside for now (Patrick, 2026-12-11):
  the work assumes no file name contains a `*`, so a `*` in a path is always a pattern; `?` and `[` in a
  name raise the same question. Until this is
  answered, such a file can only be reached through its folder or a pattern, which falls short of AC-5.
- The screens and pages that write or teach `folder/*`: the policy form, granting from the file tree
  ([DS-policy-from-selection](#ds-policy-from-selection)), the user guide.
- <a id="ds-stars-delete-shown"></a>Whether delete on `folder/*` deletes an empty subfolder it shows
  (`folder/a/`). Built as before: the folder is checked, then each file in it, so an empty one is deleted
  and one holding files isn't.
- <a id="ds-stars-open-shown"></a>What opening a folder that is shown and no more (`folder/a/` under
  `folder/*`) gives: an empty listing, or a refusal. Built as before: an empty listing.
- <a id="ds-stars-alone"></a>What `*` on its own means and whether it can be saved. By the rule it is one
  top-level name, which names no file. Built: refused when saved, because the bucket is named in full;
  `**` is everything.

**Scale.** Matching one policy against one path is no more work than today. The indexes of
[DS-policy-index](#ds-policy-index) look a folder grant up rather than match it: `**` is held for every
path; `folder/**` is held by its folder and grants a request when one of the request's folders is that
folder; `folder/*` is held by its folder too and grants a request whose parent is that folder. Only a
folder written without a pattern character or an empty part is looked up; any other path is a pattern,
as before. The narrowed Casbin enforcer files all three at their folder and lets `covers()` decide.
Measured on 11 December 2026 in the backend image (amd64, emulated on an arm64 laptop, median of three
runs) with [AC-11](../requirements/access-control.md#ac-11)'s scenario: 1,000 folder grants of the
user's, 100 patterns, 9,000 policies of other users, and 100,000 files, half of which the grants reach.
Before (`sub-N/*` read at any depth) and after (`sub-N/**`, then `sub-N/anat/*`):

| | One check | 10,000-entry listing | 100,000-file folder |
|---|---|---|---|
| Policy index, before | 5 µs | 55 ms | 551 ms |
| Policy index, after | 6 µs, 6 µs | 60 ms, 59 ms | 600 ms, 604 ms |
| Narrowed Casbin, before | 27 µs | 57 ms | 511 ms |
| Narrowed Casbin, after | 34 µs, 30 µs | 71 ms, 65 ms | 654 ms, 596 ms |

These figures time the file tree's call (`get_allowed_actions`), and there every figure is inside AC-11's
targets (1 ms, 200 ms, 1 s). The S3 routes check differently. With the narrowed enforcer, a listing or a
folder operation checks each file through `validate_policy`, about 25 µs a check: a 10,000-entry listing
takes about 0.25 s and a 100,000-file folder 2.4–3.1 s, outside the 200 ms and 1 s targets. The index
checks them in one call (`validate_resources`): about 22 ms and 0.22 s. Across 169 shapes of a
100,000-file folder (depth, breadth, where the grants sit, patterns), the narrowed enforcer took 1.3–48 s
and the index 0.16–35 s (some of the narrowed enforcer's were timed only before its patterns were
compiled); on both, many patterns that need the files' own ending cost most. Deep, wide
trees cost the narrowed enforcer more (up to 5.9 s), partly because its cache of rows filed above each
folder is emptied at 4,096 entries, and its first pass over 100,000 folder grants, before their patterns
are compiled, took 20–54 s. Measured 11–12 December 2026 on
`feat/path-stars`, `perf/casbin-narrowed` and `perf/policy-index` with `**` (one machine, two runs,
not yet repeated by anyone else). Corrected 12 December 2026: this section first said every figure was
inside the targets. Two sets of runs differed by up to 17%, so
the index's change is within that spread; the narrowed enforcer's listings are 14–28% slower, a cause
not yet measured. `tests/test_policy_index.py` and `tests/test_narrowed_enforcer.py` time both folder
shapes against the targets.

### <a id="ds-listing-action"></a>DS-listing-action. The listing API takes an action

Decided by Patrick, 2026-10-27. `GET /api/tree/{folder_id}` filtered on `read` only, so a write-only or
delete-only user couldn't list their own files through the API (AC-1). "Any action implies read" was
rejected: write on a study folder must not show other participants' files, since a site uploads its
participant's data without seeing the others. The listing API takes `access=read|write|delete`
(default `read`), filtered per action as the screens are. Built in `bug/listing-per-action`.

### <a id="ds-bundle-recheck"></a>DS-bundle-recheck. Access is checked again when a bundle is downloaded

A multi-file download (bundle) is checked per file when it's created. Its owner is recorded, so only
the person who asked can fetch it (`bug/INN-272-bundle-owner`), and access is checked again at
download, so a policy removed in between takes effect (`bug/INN-272-recheck`).

### <a id="ds-s3-bundler"></a>DS-s3-bundler. Object storage keeps the application bundler

Decided by Patrick, 2026-10-29, walking back the plan of 2026-10-27. For object storage
(non-identifiable data by default) the application bundler stays as it is: no browser-built ZIP and
no command-line tool as the default. For POSIX (identifiable data), multi-file downloads are a ZIP
streamed by the file service on the machine, with nothing stored ([DS-posix-stream](#ds-posix-stream)).
Users know which data is identifiable and choose the storage accordingly; the portal doesn't tag it.

### <a id="ds-no-front-ends"></a>DS-no-front-ends. Nothing in front of storage

Decided by Patrick, 2026-10-27. No content delivery network or HTTP/2 proxy sits between users and
storage, even one that relays bytes unchanged. So browsers keep HTTP/1.1's six connections per host to
object storage, and storage must be reachable from users' machines. Both are accepted limits of the
browser path. Relaxed for non-identifiable data's bundles by [DS-s3-bundler](#ds-s3-bundler).

### <a id="ds-tls-in-service"></a>DS-tls-in-service. The POSIX file service serves HTTPS itself

Follows from [DS-no-front-ends](#ds-no-front-ends): users' machines, including external
collaborators', connect to the file service directly, so it terminates TLS itself, given the host's
certificate and key (`GATEWAY_TLS_CERT`, `GATEWAY_TLS_KEY`). Found missing in the first run on a real
machine (2026-10-31). Built on `posix/stack` ("feat(posix): the file service serves HTTPS itself when
given a certificate").

### <a id="dt-py-bundler"></a>DT-PY-BUNDLER. Retire the Python bundler

Decided by Patrick, 2026-10-31, after a review of both bundlers. The Python bundler duplicated the
Java one's job lifecycle, and its de-duplication of identical requests would give two users one
bundle, which clashes with one owner per bundle (INN-272). The Java bundler is the only one, and the
`BUNDLER_PROVIDER` switch is gone. Built in `chore/retire-python-bundler`.

### <a id="r-specific"></a>R-SPECIFIC. What "the specific solution" means for this year's machines

Open with the technical team (RDT), from the planning meeting of 2026-10-27. This year's machines have
administrator access. The question is whether "the specific solution" for them still has a file
service on the machine with signed links (the current design), or has the portal read the files
itself with no file service (a different design, which would need a rewrite for partners' machines).

### <a id="px-imagetech-upload"></a>PX-IMAGETECH-UPLOAD. How ImageTech uploads reach the POSIX machine

Seen on site by Patrick, 2026-10-31. A technician uploads from a desktop connected to the imaging
machine, where scans land. It has internet access over HTTPS, possibly through a VPN. The POSIX
machine for identifiable data is in SFU's data centre, so uploads leave the hospital network. Routing
into the POSIX machine is for the system administrators.

## POSIX storage

### <a id="ds-namespace"></a>DS-namespace. One namespace per POSIX instance

Proposed by Patrick, 2026-10-22; not yet confirmed (R-NAMESPACE). Each POSIX instance has one
namespace, used like a bucket name in paths, policies and the file tree.

### <a id="ds-link-reuse"></a>DS-link-reuse. Links are reusable until they expire

Decided by Patrick, 2026-10-22. A link can be used again until it expires, so a download can resume
([PX-5](../requirements/posix-storage.md#px-5)); expiry is checked when a download starts or resumes.
Built in `posix/base`.

### <a id="ds-admin-where-needed"></a>DS-admin-where-needed. Administrator access only where a requirement needs it

Proposed by Patrick, 2026-10-28 ([PX-8](../requirements/posix-storage.md#px-8)). One build runs
without administrator access (the file service runs as one account that holds the data, and the
portal's links alone decide access) or with it (temporary IDs, DS-temp-ids). Scouting
(`posix/scout`).

### <a id="ds-temp-ids"></a>DS-temp-ids. With administrator access, the operating system enforces each grant

Decided by Patrick, 2026-10-23. The web-facing service can't open data files; a root access broker
opens each requested file as a temporary user ID with one ACL entry on that file, so the operating
system enforces each grant. Uploads are staged outside the data tree and placed by the broker;
symbolic links are never followed. Scouting (`posix/scout`).

### <a id="ds-grant-per-approval"></a>DS-grant-per-approval. One temporary ID per approval, not per link

Decided by Patrick, 2026-10-27, replacing one per link. The links of one approved request share an
approval ID, so a 10,000-file download uses one temporary ID. The approval lasts until its latest link
expires; the ID is then cleared and quarantined before reuse. Scouting (`posix/scout`).

### <a id="ds-default-access-mode"></a>DS-default-access-mode. A machine runs user-per-approval unless set otherwise

Decided by Patrick, 2026-11-04. `GATEWAY_ACCESS` chooses the mode per machine: `user-per-approval`
(the default; DS-temp-ids) or `shared-account` (one account holds the data). Scouting
(`posix/scout`).

### <a id="ds-os-audit"></a>DS-os-audit. The machine's own records trace each temporary ID to a person

Proposed by Patrick, 2026-10-23 ([PX-10](../requirements/posix-storage.md#px-10)). With administrator
access, the access broker writes one line per operation (link, temporary ID, portal user, path,
approval), so the operating system's audit records trace to a person. File names in these lines may
identify participants ([D7](../questions/use-cases.md#d7)). Scouting (`posix/scout`).

### <a id="ds-data-owner"></a>DS-data-owner. The exposed area keeps owners and groups, closed to everyone else

Decided by Patrick, 2026-10-31, replacing the data-owner layout of 2026-10-23. Administrators grant
direct access with groups or ACL entries ([PX-9](../requirements/posix-storage.md#px-9)); the
portal never changes owners or groups and adds only temporary-ID entries. New files and uploads take
the folder's group and default entries. The layout tool (`python -m app.layout`) reports and fixes
what differs. Scouting (`posix/scout`).

### <a id="ds-backend-signing"></a>DS-backend-signing. Links are signed in the backend

Requested by Alireza Ensan, 2025-10. The backend signs every storage link (RS256) and publishes the
public keys; the file service verifies with them. The key comes from a setting, never generated per
process, so a restart or a second replica keeps links valid. Replaces the prototype's separate issuer
and its single-use tokens. Built in `posix/base`.

### <a id="ds-posix-stream"></a>DS-posix-stream. Multi-file POSIX downloads are one ZIP streamed by the file service

Decided by Patrick, 2026-10-22, reinstated 2026-10-29 ([PX-13](../requirements/posix-storage.md#px-13),
[PX-14](../requirements/posix-storage.md#px-14)). Nothing is built ahead or stored. Entries are
stored (not compressed) and ZIP64 in a fixed order, so the length is exact and any byte range can be
rebuilt: a broken download resumes, and restarts if any file changed. Object storage keeps the
bundler (DS-s3-bundler). Scouting (`posix/scout`).

### <a id="ds-file-list-fetch"></a>DS-file-list-fetch. A multi-file link names its approval; the file service fetches the list

Proposed, 2026-10-29. The portal checks every file, records the approved list and signs one link
carrying the approval ID and the list's digest. The file service fetches the list from the portal
with that link and refuses a list whose digest differs. Scouting (`posix/scout`).

### <a id="ds-link-lifetime"></a>DS-link-lifetime. How long links last for long downloads

Open; deferred until it comes up (Patrick, 2026-10-29). Multi-file links last
`BUNDLE_SOURCE_URL_EXPIRATION_SECONDS` (2 hours). With an access broker each file is opened as the
stream reaches it, so a download that outlasts its link fails partway.

## Access rules

### <a id="ds-policy-conditions"></a>DS-policy-conditions. Conditions on a policy: exclusions, file types, end dates

Decided 2026-11-01: exclusion semantics and the picker by Patrick, storage and enforcement by the
agent ([AC-6](../requirements/access-control.md#ac-6), [AC-8](../requirements/access-control.md#ac-8), and
then AC-10, since retired). Conditions are one optional field on a policy,
read only by the decision layer (`rules.py`). Exclusions belong to one folder policy; ticking a folder
and unticking items in it makes one policy with exclusions. File types are classified by path when
deciding, through the standard's plugin. End dates are enforced when deciding, with reminders before.

8 December 2026: exclusions retired with AC-10 ([C5](../questions/use-cases.md#c5) reversed). Conditions are
file types and end dates; the picker makes one folder policy per ticked folder instead of one policy
with exclusions. Removing exclusions from `rules.py` is still to do.

### <a id="ds-policy-from-selection"></a>DS-policy-from-selection. Granting by choosing from the file tree

Decided by the agent, 2026-10-31. A ticked folder (no filter) becomes that folder and everything in
it; ticked files become one rule each, never collapsed; under a filter, one rule per file shown. The
result is previewed in plain words before saving, and saved through the policy API.

### <a id="ds-check-access"></a>DS-check-access. Check Access: can this person do this here, and which policy says so

Decided by the agent, 2026-11-02. `GET /api/policies/check` and a Check Access panel, answered by the
decision layer with the policies that allow it; scoped like the policy list.

### <a id="ds-broad-grant-warning"></a>DS-broad-grant-warning. A warning when a policy covers a whole instance or bucket

Decided by the agent, 2026-11-03. One sentence above Create Policy when a policy covers the whole
instance or a whole bucket, typed or ticked. It warns and doesn't block.

### <a id="ds-grant-extent-preview"></a>DS-grant-extent-preview. Show a policy's extent before it's saved

Open: before saving, show how many files a policy covers now, and that files added later are
included.

### <a id="ds-policy-reason"></a>DS-policy-reason. Record why each policy exists

Open: a reason field on the policy.

### <a id="ds-effective-access-view"></a>DS-effective-access-view. Who has access, beside each file

Dropped by Patrick, 2026-11-02: Check Access answers a person's access, and project grants
(DS-relationship-grants) show access by relationship.

### <a id="ds-rename-warning"></a>DS-rename-warning. A warning when renaming something others hold by name

Deferred by the agent, 2026-11-02: the portal has no rename or move action (renames happen in
storage, then sync), so a warning has nowhere to appear. Build it with a rename action.

### <a id="ds-move-prompt"></a>DS-move-prompt. Offer to carry access over when a file moves

Open, with DS-rename-warning: access is by name ([AC-5](../requirements/access-control.md#ac-5)), so
a move ends it; the portal could offer to move the policy too.

### <a id="ds-relationship-grants"></a>DS-relationship-grants. A project can hold grants

Proposed ([AC-12](../requirements/access-control.md#ac-12)). A policy's subject may be a project;
membership gives access and leaving removes it, with nothing to clean up. The project's grants are
its data scope, and its terms (end dates) ride on them. A manager manages membership and
grants only within what the project holds. Check Access says "via project X"; direct grants show as
exceptions. Steps after the cuts wait on
[REL-MEMBERSHIP-ACCESS](../questions/portal.md#rel-membership-access). Scale: one indexed query for a
person's rules plus their projects'.

### <a id="ds-access-records"></a>DS-access-records. Access records: one per request, chained so changes show

Proposed ([AC-9](../requirements/access-control.md#ac-9), [C2](../questions/use-cases.md#c2)). One
request record (time, user, action, instance, link ID, outcome) and one row per file touched, in the
portal's PostgreSQL. Records are chained, one value per request, with the latest value kept outside
the database ([AR-ANCHOR](../questions/portal.md#ar-anchor)). A record is written before the backend
answers; if it can't be, the request fails. Administrators read all records, data owners their own
([AC-OWNER](../questions/portal.md#ac-owner)). Scale: about 250 bytes per file row; a
100,000-file request adds under 1 s (timing test, as AC-11).

### <a id="ds-policy-index"></a>DS-policy-index. Deciding from an index of each user's policies

Open, for the team ([AC-11](../requirements/access-control.md#ac-11)). Shown on branch
`perf/policy-index`, on top of !175's. Today every check runs `model.conf`'s matcher over every stored
policy, all users' (about 27 ms with 10,000 stored). The alternative: the policy manager indexes one
user's policies on one storage instance by path prefix and answers `covers()`'s two questions from it,
walking up the request's folders (is one held?) and, for a folder, one lookup in the folders above
what's held. Patterns are filed under the folders before their first wildcard and still decided by
`grants()` and `leads_to()`. Casbin keeps loading and saving policies; its matcher no longer decides.
The enforcer counts every change to its policies, through the manager or not, and the next check
rebuilds. A second backend process sees another's change no sooner than Casbin does today: the index
is built from the enforcer's own copy.

**Scale.** With 10,000 policies stored: one check 0.006 to 0.044 ms, 1,000 files 6 to 44 ms, 100,000
files 0.6 to 1.1 s; the first check after any change 8 to 173 ms, since every change regroups all
stored policies. Memory per user checked since the last change: one entry per policy they hold and per
folder above it. A check grows with the path's depth and the patterns filed at its folders, not with
the number stored; a rebuild grows with the number stored. Timing test: `tests/test_policy_index.py`,
against AC-11's targets. 0 different decisions from `covers()` over every policy in 9,000,000
compared.

**Third option: Casbin's matcher over the policies on the request's path.** Shown on branch
`perf/casbin-narrowed`, on top of !175's, for keeping Casbin deciding. `NarrowedEnforcer`, a Casbin
`Enforcer`, files each user's policies on one instance by path, action and (patterns) the file ending
they need, beside Casbin's store, and hands Casbin's own `enforce_ex` only the policies that could cover
the request: those filed at the request and the folders above it, and for a folder those filed below it.
`model.conf`, the adapter and the endpoints don't change; the file tree reads the same filing. Any
change to the store drops the filing. If `model.conf`'s matcher stops being a top-level `&&` of
`r.sub == p.sub`, `r.dom == p.dom` and `covers(r.obj, p.obj)` with an allow-only effect, every check
walks every stored policy again.

**Scale.** In the backend container, 10,000 stored:
- One check takes 16 µs, whether 5 or 3,000 are held, at any depth up to 50, and with 100,000 stored.
- A 10,000-entry file listing takes 0.07 to 0.13 s.
- 100,000 files take 1.65 s, one Casbin check per file, so AC-11's 1 s isn't met. Meeting it needs
  fewer checks per request ([AC-16](../requirements/access-control.md#ac-16), AC-FOLDER-OPS).
- 10,000 folder entries under pattern grants take 0.26 s, the cost of `covers()`' "leads to".
- Many patterns on one folder that need the same file ending are each tried: 7.5 ms a denied check at
  1,000.
- The first check after any change takes 3 to 13 ms (24 ms at 100,000 stored), since every change files
  all stored policies again.
- Memory per user checked since the last change: one entry per policy they hold, per action and file
  ending.
- Timing test: `tests/test_narrowed_enforcer.py`, against the check and listing targets. 0 different
  decisions from a plain Casbin enforcer in 2,400,000 random checks with changes between them.

## Data standards and notifications

### <a id="ds-standard-seam"></a>DS-standard-seam. One validation seam

Proposed ([STD-1](../requirements/data-standards.md#std-1)). A dataset declares its standard; a
validator per standard plugs in (`DATA_STANDARDS`, default `bids`).

### <a id="ds-standard-generalize"></a>DS-standard-generalize. Generalize the seam for a second standard

Open; waits for a second standard ([STD-WHICH](../questions/portal.md#std-which)).

### <a id="ds-notify-seam"></a>DS-notify-seam. Notifications are recorded per user; channels plug in

Decided by the agent, 2026-10-30 ([NT-1](../requirements/notifications.md#nt-1)). Each notification
is stored per user in the portal (MongoDB); delivery channels (in the portal, email) plug in, so
either answer to [NT-NOTIFY](../questions/portal.md#nt-notify) works.
