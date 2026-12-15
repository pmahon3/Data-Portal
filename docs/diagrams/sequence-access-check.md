# Access Check Sequences

Casbin's enforcer, extended as `TreeEnforcer` (`core/services/policies/casbin/tree_enforcer.py`), decides
each request from the user's policy tree on that storage instance (`core/utils/policy_tree.py`). Casbin
still loads the policies from MongoDB at startup, holds them and saves changes; its own matcher is never
run. The policy manager asks the enforcer: for one path it calls `enforce`, and for many paths or a file
tree it takes the user's tree from the enforcer (`user_policies`) and walks it.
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
    participant CE as Casbin Enforcer
    participant PT as PolicyTree

    E->>PM: validate_policy(policy), validate_resources(paths) or lister(actions)
    PM->>CE: enforce(user, instance, path, action) or user_policies(user, instance)
    opt no tree yet, or the user's policies changed
        CE->>PT: PolicyTree(the user's policies)
    end
    alt one path
        CE->>PT: decide(path, action)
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

Trees are built on demand, not at startup or when a policy is saved. Casbin's enforcer
(`core/services/policies/casbin/tree_enforcer.py`) builds a user's tree from their policies in its copy
at their first check and keeps it for their later checks. A change that names its policies (add, remove,
update, a removal filtered by user and instance, which is how the policy manager removes one) touches only
the users named: each reads their policies again at their next check, and nobody else's checks are
slowed. After a reload, or a removal filtered some other way, the first check groups the stored policies
by user once. Either way a user's tree is built again only if their policies differ from those
it was built from, and a run of changes with no check between them costs one build, at the next check.

```mermaid
%% check: tree-lifecycle
stateDiagram-v2
    [*] --> NoTree: app starts
    NoTree --> Built: the user's first check
    Built --> Built: another check, or a change or reload that leaves the user's policies the same
    Built --> NoTree: one of the user's policies changes, here or in a reload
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
    CE->>CE: _changed(): the change is noted
```

The next check for that user builds their tree again. The enforcer notes every change made through
Casbin, whoever makes it, and a reload (`load_policy`) the same way: a Casbin watcher whose callback is
`load_policy` brings in another backend process's changes. No watcher is set up yet, so until one is, a
change written straight to MongoDB or by another process isn't seen until restart.
