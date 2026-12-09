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
for several. Both reach the same index, which holds a node for each path a policy names and for every
folder above it. One walk down the requested path, from the root, answers each action with ALL (every
path the request names), SOME (a folder that leads to something held) or NONE. The storage routes allow
ALL or SOME, as `model.conf`'s matcher did.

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
        PM->>CE: get_policy()
        CE-->>PM: every stored policy, from memory
        PM->>PM: group them by user and instance
    end
    opt no index yet for this user and instance
        PM->>PI: PolicyIndex(the user's policies)
        PI->>PP: is_pattern(path), for each policy
        PI->>PI: head_of(pattern) and _node(path): a node for each policy's path and every folder above it
    end
    alt one action, from validate_policy
        PM->>PI: covers(path, action)
        PI->>PI: reach(path, action)
    else from get_allowed_actions: every action asked, or only the one
        PM->>PI: reach(path), or reach(path, action) when one action is asked
    end
    loop each folder of the path from the root, then the path itself: one lookup, stopping where nothing is held
        Note over PI: ALL gains the actions held on everything below this folder. At the path's own node, first ALL gains the actions held on it and a folder's SOME those held further down
        opt a pattern is filed at this folder, for an action not yet found
            PI->>PP: grants(pattern, path) for a file, leads_to(path, pattern) for a folder
        end
    end
    alt from validate_policy
        PI->>PI: answer(action)
        PI-->>PM: ALL or SOME is True, NONE is False
    else from get_allowed_actions
        PM->>PI: answer(action), for each action
    end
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
    Note over PM,CE: The next check finds the count moved, groups the policies again and rebuilds the user's index.
```

A change written straight to MongoDB, or by another backend process, isn't in this process's copy
until it reloads; Casbin's own matcher had the same limit.
