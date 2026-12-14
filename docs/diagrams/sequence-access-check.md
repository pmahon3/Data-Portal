# Access Check Sequences

The policy manager decides each request from the user's policy tree on that storage instance
(`core/utils/policy_tree.py`). Casbin only loads the policies from MongoDB at startup and saves changes.
`backend/tests/test_access_check_diagram.py` runs each flow below and fails if the diagram and the
code's calls disagree.

## Deciding a request

A path is read one name at a time from the top of the tree. It stops at no once nothing can match, and
at yes once it reaches a folder held whole (`folder/**`). A route that opens one thing asks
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

Trees are built on demand, not at startup or when a policy is saved. At the first check after startup,
the policy manager groups Casbin's copy of the policies by user and instance; a user's tree is built
from their group at their first check, kept for their later checks, and dropped when one of their
policies changes.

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
