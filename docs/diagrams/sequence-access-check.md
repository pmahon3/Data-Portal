# Access Check Sequences

How the backend decides whether a user may read, write or delete a path, and how a change to the
policies reaches the next decision. The policy manager decides from each user's policy tree
on each storage instance (`core/utils/policy_tree.py`); Casbin only loads and saves the policies.

Every diagram here is checked against the code by `backend/tests/test_access_check_diagram.py`. The
sequences run with a call tracer on, and the test fails if a diagram names a call the code doesn't make,
leaves out a call the code makes between its participants, or puts them in a different order. The map of
requests is checked against the routes' code.

## Which requests check what

Each request asks the policy manager in one of three ways. A route that opens one thing asks
`validate_policy` once. A route that touches many files asks `validate_resources` once with all their
paths, so the user's tree is found once and each folder is read once. The file tree asks `walker` once
per request, then asks the walker about each folder and file it shows. All three come to the same
decision: [Deciding a request](#deciding-a-request).

```mermaid
%% check: requests
flowchart LR
    subgraph tree["File tree: file_tree_db.py, read from PostgreSQL"]
        r_dashboard_db["GET /api/tree/dashboard/{instance}<br/>a bucket's whole tree"]
        r_dashboard_children_db["GET /api/tree/dashboard/{instance}/children<br/>one folder's children"]
    end
    subgraph one["One path: s3_endpoints.py"]
        r_get_root["GET /api/tree/root"]
        r_create_folder["POST /api/tree/folders"]
        r_ensure_folder_path["POST /api/tree/folders/ensure-path"]
        r_folder_upload_complete["POST /api/tree/folders/upload/complete"]
        r_upload_init["POST /api/tree/files/upload/init"]
        r_upload_complete["POST /api/tree/files/upload/complete"]
        r_download_url["GET /api/tree/files/{file}/download-url"]
        r_delete_file["DELETE /api/tree/files/{file}"]
    end
    subgraph many["Many paths: s3_endpoints.py"]
        r_list_children["GET /api/tree/{folder}"]
        r_folder_upload_init["POST /api/tree/folders/upload/init"]
        r_delete_folder["DELETE /api/tree/folders/{folder}"]
        r_create_asset_bundle["POST /api/tree/bundle/zip"]
    end
    r_validate_policy["POST /api/policies/validate"]

    m_walker(["walker<br/>one user and instance, then path after path"])
    m_validate_policy(["validate_policy<br/>one path, one action"])
    m_validate_resources(["validate_resources<br/>many paths, one action, one tree"])

    r_dashboard_db -->|"once; then each root, folder and file whose folder passed"| m_walker
    r_dashboard_children_db -->|"once; then each root, or the folder and each child"| m_walker
    r_get_root --> m_validate_policy
    r_create_folder --> m_validate_policy
    r_ensure_folder_path --> m_validate_policy
    r_folder_upload_complete -->|"each file uploaded, one at a time"| m_validate_policy
    r_upload_init --> m_validate_policy
    r_upload_complete --> m_validate_policy
    r_download_url --> m_validate_policy
    r_delete_file --> m_validate_policy
    r_validate_policy --> m_validate_policy
    r_list_children -->|"the folder"| m_validate_policy
    r_list_children -->|"its folders, then its files"| m_validate_resources
    r_folder_upload_init -->|"the folder"| m_validate_policy
    r_folder_upload_init -->|"every file it would write, replacements too"| m_validate_resources
    r_delete_folder -->|"the folder"| m_validate_policy
    r_delete_folder -->|"every object under it, listed from storage"| m_validate_resources
    r_create_asset_bundle -->|"every file chosen"| m_validate_resources
```

## Starting up

The policy manager is created once, when the app starts (`lifespan` in `api/v0_1/app.py`), and every
request shares it. Casbin's adapter reads every policy from MongoDB into the enforcer's memory then, and
never again while the process runs; nothing is grouped or built until the first check.

```mermaid
%% check: startup
sequenceDiagram
    participant E as App startup
    participant INJ as injectors
    participant PM as PolicyManager
    participant DB as MongoDB adapter
    participant CE as Casbin Enforcer

    E->>INJ: get_policy_manager(), once, when the app starts
    INJ->>PM: PolicyManager()
    PM->>DB: Adapter(client, db_name)
    PM->>CE: Enforcer(model.conf, adapter)
    CE->>CE: load_policy()
    CE->>DB: load_policy(model): every stored policy, into memory
    PM->>CE: add_function("covers", covers) and enable_auto_save(True)
    Note over PM,CE: Nothing is grouped or built yet: the first check does that, from memory.
```

## Deciding a request

A user's policies on one storage instance make one policy tree (`PolicyTree` in
`core/utils/policy_tree.py`): a tree of the parts of their paths, one branch per name or pattern. A
path is decided by reading it one name at a time from the top, keeping the branches still in play.
Once nothing is left in play, the answer is no; once a branch ends at a folder held whole (`folder/**`),
the answer is yes for everything below it. `validate_resources` reads its paths as one tree of names,
so a folder shared by many paths is read once, and nothing under a folder that can't lead to a policy
is read at all. A name no well-formed path has (empty, `.`) and a policy the save check would refuse
are decided by `covers()` on the whole path, as before.

```mermaid
%% check: access-check
sequenceDiagram
    participant E as Endpoint
    participant PM as PolicyManager
    participant CE as Casbin Enforcer
    participant PT as PolicyTree
    participant PP as policy_paths

    E->>PM: validate_policy(policy) or validate_resources(user, instance, paths, action)
    opt one path: validate_policy
        PM->>PP: is_safe_request_path(path): an unsafe path is refused before any tree is found
    end
    PM->>PM: _tree(user, instance)
    opt the first check, or policies changed since they were last grouped
        PM->>CE: get_policy()
        CE-->>PM: every stored policy, from memory
        PM->>PM: read again the policies of the users and instances changed (every policy at the first check, or after a user's policies are all removed)
    end
    opt no tree yet for this user and instance
        PM->>PT: PolicyTree(the user's policies): nothing is built until an action is first asked
    end
    alt one path
        PM->>PT: decide(path, action)
    else several paths: validate_resources
        PM->>PT: decide_all(paths, action): the paths as one tree of names, each folder read once
    end
    opt the first time this action is asked of this tree
        PT->>PP: is_pattern(path), for each policy for the action or for "*", to file its parts as names or patterns
    end
    PT->>PT: step(state, name), one name at a time from the top, stopping when nothing is left in play or a held folder is reached
    opt a name no well-formed path has, or a policy the save check would refuse
        PT->>PP: covers(path, policy), on the whole path
    end
    opt several paths: validate_resources
        PM->>PP: is_safe_request_path(path), for each path: an unsafe one is refused whatever the tree says
    end
    PT-->>PM: whether the action is allowed, for each path
    PM-->>E: True or False, or one answer per path
```

## Listing a folder: the file tree

The file tree (`file_tree_db.py`) asks for one walker per request. The walker keeps the state each
folder reached, so a folder or file is decided in one step from the folder it is in: a listing of
*n* children costs *n* steps, however deep the folder is.

```mermaid
%% check: file-tree
sequenceDiagram
    participant E as file_tree_db
    participant PM as PolicyManager
    participant CE as Casbin Enforcer
    participant PT as PolicyTree
    participant PP as policy_paths

    E->>PM: walker(user, instance, the tab's actions), once per request
    PM->>PM: _tree(user, instance), as in deciding a request
    opt policies changed, or no tree yet
        PM->>CE: get_policy()
        PM->>PT: PolicyTree(the user's policies)
    end
    PM->>PT: Walker(tree, actions)
    loop each root, folder and file shown, folders before what's in them
        E->>PT: allowed_actions(path, actions)
        PT->>PP: is_safe_request_path(path)
        opt the first time an action is asked of this tree
            PT->>PP: is_pattern(path), for each policy for the action or for "*"
        end
        PT->>PT: step(state, name) from the nearest folder already read: one step for a child
    end
```

## Scale

A tree holds each part of each policy once, so it grows with the length of the user's policies on
that instance, and is built for an action only when that action is first asked. Deciding a path costs
one step per name of the path, each a lookup by name plus a match against each pattern at that
branch: it doesn't grow with the number of policies that can't match there. A file tree listing costs
one step per child shown, and a folder operation over *n* files costs at most one step per distinct
folder and file in their paths. The targets AC-11 proposes (one check under 1 ms, a 10,000-entry
listing under 200 ms, a 100,000-file folder under 1 s) are timed by
`backend/tests/test_policy_manager_trees.py`, for a user holding 1,100 policies among 10,000 stored.
Trees are kept per user and instance while the process runs, with no bound on how many.

## Changing a policy

Every change goes through the policy manager (`add_policy`, `remove_policy`,
`remove_user_policy_store`): Casbin's enforcer saves it to MongoDB, then the manager drops the tree of
the user and instance it changed. Nothing is rebuilt at the time of the change: the next check for that
user reads their policies again. A change made on the enforcer itself isn't seen by a tree already built.

```mermaid
%% check: policy-change
sequenceDiagram
    participant E as Endpoint
    participant PM as PolicyManager
    participant CE as Casbin Enforcer
    participant DB as MongoDB adapter

    E->>PM: add_policy(policy) or remove_policy(policy)
    PM->>CE: add_policy(user, instance, path, action) or remove_filtered_policy(0, user, instance, path, action)
    CE->>CE: _add_policy() or _remove_filtered_policy(): change the policies in memory
    CE->>DB: add_policy() or remove_filtered_policy(): save the change
    PM->>PM: _changed((user, instance)): drop their tree, and note their policies to read again
    Note over PM,CE: The next check for that user and instance reads their policies again and builds their tree.
```

A change written straight to MongoDB, or by another backend process, isn't in this process's copy until
the process restarts: nothing reloads the policies after startup. Casbin's own matcher had the same limit.
