# Access Check Sequences

How the backend decides whether a user may read, write or delete a path, and how a change to the
policies reaches the next decision. The policy manager decides from an index of each user's policies
on each storage instance (`core/utils/policy_index.py`); Casbin only loads and saves the policies.

All three diagrams are checked against the code: `backend/tests/test_access_check_diagram.py` runs these
flows with the call tracer on and fails if a diagram names a call the code doesn't make, leaves out a
call the code makes between these participants, or puts them in a different order.

## Starting up

The policy manager is created at the first request that needs it. Casbin's adapter then reads every
policy from MongoDB into the enforcer's memory, once; nothing is grouped or indexed until the first
check.

```mermaid
%% check: startup
sequenceDiagram
    participant E as Endpoint
    participant INJ as injectors
    participant PM as PolicyManager
    participant DB as MongoDB adapter
    participant CE as CountingEnforcer

    E->>INJ: get_policy_manager(), on the first request that needs it
    INJ->>PM: PolicyManager()
    PM->>DB: Adapter(client, db_name)
    PM->>CE: CountingEnforcer(model.conf, adapter)
    CE->>CE: load_policy()
    CE->>DB: load_policy(model): every stored policy, into memory
    PM->>CE: add_function("covers", covers) and enable_auto_save(True)
    Note over PM,CE: Nothing is grouped or indexed yet: the first check does that, from memory.
```

## Deciding a request

The storage routes call `validate_policy` for one action; the file tree calls `get_allowed_actions`
for several. Both take the same path through the index.

```mermaid
%% check: access-check
sequenceDiagram
    participant E as Endpoint
    participant PM as PolicyManager
    participant CE as CountingEnforcer
    participant PI as PolicyIndex
    participant PP as policy_paths

    E->>PM: validate_policy(policy) or get_allowed_actions(user, instance, path, actions)
    PM->>PP: is_safe_request_path(path)
    PM->>PM: _index(user, instance)
    PM->>CE: read the change count
    opt the count moved since the policies were last grouped
        PM->>CE: touched_since(count): the users and instances the changes since then could touch
        PM->>CE: get_policy()
        CE-->>PM: every stored policy, from memory
        PM->>PM: read again the policies of those users and instances, dropping their indexes (every policy is grouped again at the first check, after a reload, or after a change that could touch anyone)
    end
    opt no index yet for this user and instance
        PM->>PI: PolicyIndex(the user's policies)
        PI->>PP: is_pattern(path), for each policy
        PI->>PI: folder_grant(path), head_of(pattern) and folders_of(path), to fill everything, files, folders at any depth (folder/**), folders held one level deep (folder/*), patterns and above
    end
    PM->>PI: covers(path, action)
    PI->>PI: grants(path, action): walk up the path's folders, from folders_of(path), one lookup each, and one for its parent_of(path)
    opt a pattern is filed under one of the path's folders, for the name's ending or for any
        PI->>PP: grants(pattern, path)
    end
    opt the path is a folder and nothing on its way up is held
        PI->>PI: leads_to(folder, action): one lookup in above
        opt a pattern is filed under one of the folder's folders
            PI->>PP: leads_to(folder, pattern)
        end
    end
    PI-->>PM: whether the action is allowed
    PM-->>E: True or False, or the allowed actions
```

## Changing a policy

Every change goes through Casbin's enforcer, which saves it to MongoDB and counts it. Nothing is
rebuilt at the time of the change: the next check sees the count has moved.

```mermaid
%% check: policy-change
sequenceDiagram
    participant E as Endpoint
    participant PM as PolicyManager
    participant CE as CountingEnforcer
    participant DB as MongoDB adapter

    E->>PM: add_policy(policy) or remove_policy(policy)
    PM->>CE: add_policy(user, instance, path, action) or remove_filtered_policy(0, user, instance, path, action)
    CE->>CE: _add_policy() or _remove_filtered_policy(): change the policies in memory
    CE->>DB: add_policy() or remove_filtered_policy(): save the change
    CE->>CE: add one to the change count
    CE->>CE: note the user and instance the change could touch
    Note over PM,CE: The next check finds the count moved, reads that user's policies on that instance again and rebuilds their index.
```

A change written straight to MongoDB, or by another backend process, isn't in this process's copy
until it reloads; Casbin's own matcher had the same limit.
