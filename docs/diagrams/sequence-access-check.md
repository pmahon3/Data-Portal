# Access Check Sequences

The policy manager decides each request from the user's policy tree on that storage instance
(`core/utils/policy_tree.py`). Casbin only loads the policies from MongoDB at startup and saves changes.
`backend/tests/test_access_check_diagram.py` runs each flow below and fails if the diagram and the
code's calls disagree.

## What a policy tree looks like

A user's policies for one action (and their policies for every action, `*`) make one tree, one level
per name in the path. A branch is a name spelled out, a pattern such as `sub-*`, or `**` (any depth);
a ✔ marks where a policy ends. For a user holding `b/study/sub-01/**`, `b/study/sub-*/anat/*.nii`
and `b/notes.txt` to read:

```mermaid
%% check: tree-shape
flowchart TD
    root(( )) -->|name| b[b]
    b -->|name| study[study]
    b -->|name| notes["notes.txt ✔"]
    study -->|name| s01[sub-01]
    study -->|pattern| sstar["sub-*"]
    s01 -->|"**"| deep["** ✔"]
    sstar -->|name| anat[anat]
    anat -->|pattern| nii["*.nii ✔"]
```

Reading `b/study/sub-01/anat/t1.nii`: after `b/study/` one branch is in play, `study`; after `sub-01/`
two are, `sub-01` and `sub-*`, since the pattern matches the name too. `sub-01` goes on to `**`, a folder
held whole: the answer is yes, and the names after it are read without looking at a policy, only to refuse
an empty, `.` or `..` name. Reading `b/other/` leaves nothing in play: no, for it and everything below it.
A folder on the way to something granted (`b/`, `b/study/`) is allowed too, so it can be shown.

## Deciding a request

A path is read one name at a time from the top of the tree. Once nothing can match, nothing below is
looked at; below a folder held whole (`folder/**`) every name is a yes without looking at a policy. A route that opens one thing asks
`validate_policy`; one that touches many files (a folder download, delete or upload) asks
`validate_resources` once for all of them; the file tree asks for a `lister`, which decides each child
in one step from its folder.

```mermaid
%% check: access-check
sequenceDiagram
    participant E as Endpoint
    participant PM as PolicyManager
    participant PT as PolicyTree

    E->>PM: validate_policy(policy), validate_resources(paths) or lister(actions)
    PM->>PM: _tree(user, instance)
    opt no tree yet, or the user's policies changed
        PM->>PT: PolicyTree(the user's policies)
    end
    alt one path
        PM->>PT: decide(path, action)
    else many paths
        PM->>PT: decide_all(paths, action)
    else file tree
        PM->>PT: Lister(tree, actions)
        E->>PT: allowed_actions(path), for each folder and file shown
    end
    PT-->>PM: allowed or not
```

**Scale:** a decision costs one step per name in the path, however many policies are stored; a listing
costs one step per child. `backend/tests/test_policy_manager_trees.py` times the AC-11 targets.

## When a user's tree exists

Trees are built on demand, not at startup or when a policy is saved. A user's tree is built from their
policies in Casbin's copy at their first check, kept for their later checks, and dropped when one of
their policies changes. A run of changes with no check between them costs one build, at the next check.

```mermaid
%% check: tree-lifecycle
stateDiagram-v2
    [*] --> NoTree: app starts
    NoTree --> Built: the user's first check
    Built --> Built: another check reuses it
    Built --> NoTree: one of the user's policies changes
    Built --> [*]: app restarts
```

Memory follows who has checked something since the last restart: about 1 KB per policy of each such
user, on top of Casbin's copy (about 0.4 KB per policy), measured with 10,000 policies. Nothing drops a
tree for being idle, so the most it can reach is a tree for every user.

## Changing a policy

```mermaid
%% check: policy-change
sequenceDiagram
    participant E as Endpoint
    participant PM as PolicyManager
    participant CE as Casbin Enforcer

    E->>PM: add_policy(policy) or remove_policy(policy)
    PM->>CE: add_policy(...) or remove_filtered_policy(...), saved to MongoDB
    PM->>PM: _changed((user, instance)): drop that user's tree
```

The next check for that user builds their tree again. A change written straight to MongoDB, or by
another backend process, isn't seen until restart.
