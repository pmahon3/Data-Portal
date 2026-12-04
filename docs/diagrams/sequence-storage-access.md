# Storage Access Diagrams

How each storage operation runs today, step by step, from the code on `development`. Every route sits
under `/api`; the tree and storage routes under `/api/tree`.

**How this page was checked (2026-12-04).** Each operation was run against the local stack on
`development` (at the merge of `bug/INN-317-postgres-unavailable`), recording in order every SQL
statement, MongoDB command, storage call, bundler call, Keycloak lookup and policy check; the diagrams
match those recordings, at two tree sizes and with 41 and 2,041 policies. Keycloak was simulated and
token decoding bypassed, so the sign-in steps and the manager branch of policy creation are read from
the code. The bundler's threading was checked with a file server that delays each file and counts the
requests open at once. Not run: storage events, the frontend's concurrency and polling, the
bundler's retries and failures, and the instance sections at the end (marked "Not reviewed"). The
local backend had OpenTelemetry pinned to 1.45.3 (newer releases break FastAPI 0.165.1), and its
`casbin` folder holds files from both `casbin` 1.43.0 and `pycasbin` 2.8.0.

## Steps every request shares

Every tree and storage request below first decodes the user's token and looks up the user's id in
Keycloak; the tree routes then look up the storage instance in MongoDB once, the storage routes twice.
The bundle status and download routes make neither lookup; the policy routes are shown in full. The
diagrams leave these steps out.

Permissions are checked against an in-memory list of **every** policy in the system: the policy
manager is created once per backend process, its Casbin enforcer loads all of MongoDB's
`casbin_rule` collection when it starts, and nothing reloads it later (see
[Policy management](#policy-management)). Two kinds of check are used:

- `get_allowed_actions(user, instance, path, actions)` (the tree routes): scans the whole list for the
  user's policies on the instance, then matches each of those against the path.
- `validate_policy` / `enforce` (the storage routes): runs the matcher on each policy in the list in
  turn, stopping at the first that allows. A denied request goes through the whole list.

A check on a folder (`bucket/folder/`) passes when the user holds a policy on the folder or on
anything inside it, for that action.

## Browsing the tree

The tree loads one folder at a time. Each access tab (read, write, delete) is a separate tree.

```mermaid
sequenceDiagram
    actor User
    participant Frontend
    participant Backend
    participant Enforcer as Policy manager<br/>(in memory)
    participant DB as PostgreSQL
    participant S3

    User->>Frontend: Open a storage card, or switch access tab
    Frontend->>Backend: GET /tree/dashboard/{instance}/children?access=read
    Backend->>S3: list_buckets
    Backend->>DB: root folders of those buckets (status complete)
    loop each root
        Backend->>Enforcer: get_allowed_actions(bucket/, access)
        opt allowed
            Backend->>DB: has child folders or files? (LIMIT 1, up to 2 queries)
        end
    end
    Backend-->>Frontend: allowed roots, each with has_children
    Note over Backend,Frontend: A root the user can't see is left out (200, never 403)

    User->>Frontend: Open a folder
    Frontend->>Backend: GET /tree/dashboard/{instance}/children?access=read&parent_id=N
    Backend->>S3: list_buckets
    Backend->>DB: the folder by id
    Backend->>Enforcer: get_allowed_actions(folder, access)
    alt denied
        Backend-->>Frontend: 403
    else allowed
        Backend->>DB: its direct child folders, then its direct files
        loop each child folder
            Backend->>Enforcer: get_allowed_actions(child folder, access)
            opt allowed
                Backend->>DB: has child folders or files? (up to 2 queries)
            end
        end
        loop each file
            Backend->>Enforcer: get_allowed_actions(file, access)
        end
        Backend-->>Frontend: allowed children
    end
    Frontend->>User: Show the folder's contents
```

## Searching the tree

Typing in the filter box sends nothing. Submitting it switches that tab to search mode: the whole tree
the user can see is fetched once and filtered in the browser. While the tab is in search mode,
opening folders sends no requests.

```mermaid
sequenceDiagram
    actor User
    participant Frontend
    participant Backend
    participant Enforcer as Policy manager<br/>(in memory)
    participant DB as PostgreSQL
    participant S3

    User->>Frontend: Submit a search
    Frontend->>Backend: GET /tree/dashboard/{instance}?access=read
    Backend->>S3: list_buckets
    Backend->>DB: root folders of those buckets
    loop each root
        Backend->>Enforcer: get_allowed_actions(bucket/, access)
        opt allowed
            Backend->>DB: every folder in the bucket (ordered by path)
            Backend->>DB: every file in the bucket
            loop each folder whose parent was allowed
                Backend->>Enforcer: get_allowed_actions(folder, access)
            end
            loop each file whose folder was allowed
                Backend->>Enforcer: get_allowed_actions(file, access)
            end
        end
    end
    Backend-->>Frontend: every allowed node
    Frontend->>User: Matches, filtered in the browser
```

A folder the user can't see is skipped with everything under it.

## Downloading

Every download, one file included, goes through the bundle route. The browser sends the files and
folders that are ticked; the backend expands each folder from the database.

```mermaid
sequenceDiagram
    actor User
    participant Frontend
    participant Backend
    participant Enforcer as Policy manager<br/>(in memory)
    participant DB as PostgreSQL
    participant S3 as Source storage
    participant Bundler
    participant BS as Bundle storage

    User->>Frontend: Download the ticked files and folders
    Frontend->>Backend: POST /tree/bundle/zip {file_ids, folder_ids, folder_name}
    opt files ticked
        Backend->>DB: the ticked files (status complete)
    end
    opt folders ticked
        Backend->>S3: list_buckets
        Backend->>DB: the ticked folders
        loop each folder
            Backend->>DB: every file under it (whole subtree)
        end
    end
    loop each file
        Backend->>Enforcer: validate_policy(bucket/key, read)
        alt denied, and ticked directly
            Backend-->>Frontend: 403 for the whole request
        else denied, reached through a folder
            Note over Backend: skipped without telling the user
        else allowed
            Backend->>Backend: presign a GET URL (2 h)
        end
    end
    alt one file allowed
        Backend-->>Frontend: single_file_url
        Frontend->>S3: GET the file
    else several files
        Backend->>Bundler: POST /bundles {files: [url, path]}
        Bundler-->>Backend: 202 + bundle id
        Backend-->>Frontend: bundle_id, processing
        par build
            Bundler->>S3: GET each file (4 at a time), staged on disk
            Bundler->>Bundler: write the ZIP
            Bundler->>BS: put the ZIP
        and poll every 2 s
            Frontend->>Backend: GET /tree/bundle/{id}/status
            Backend->>Bundler: GET /bundles/{id}
            Backend-->>Frontend: status
        end
        Frontend->>Backend: GET /tree/bundle/{id}/download
        Backend->>Bundler: GET /bundles/{id}/download
        Bundler-->>Backend: presigned ZIP URL (1 h)
        Backend-->>Frontend: result_url
        Frontend->>BS: GET the ZIP
    end
```

The status and download calls check only that the caller is signed in: not who created the bundle,
and not the policies again. The bundler checks no policies.

### Inside the bundler

Each bundler instance runs three kinds of thread for bundles: workers, each building one bundle;
download threads, each fetching one file; and one heartbeat thread per running bundle. The numbers are
the defaults in `application.properties`, which the Nomad job also uses (with 3 instances).

```mermaid
flowchart LR
    Backend["Backend"] -- "POST /bundles<br/>file URLs and paths" --> Http["HTTP thread<br/>saves the job: pending"]
    subgraph Instance["Each bundler instance"]
        Http --> Queue["Job queue<br/>100 places; full gives 503"]
        Scan["Claim scan, every 5 s<br/>up to 20 claimable jobs"] --> Queue
        Queue --> Workers["Worker pool, 5 threads<br/>one bundle each, writes its ZIP"]
        Workers -- "up to 4 files<br/>per bundle at once" --> Downloads["Download pool, 8 threads<br/>shared by all bundles"]
        Downloads -- "one staged file<br/>per download" --> Disk["Bundler disk<br/>staging files and ZIPs"]
        Disk -- "in the order<br/>downloads finish" --> Workers
        Heartbeat["Heartbeat thread per bundle<br/>renews its claim"]
    end
    Downloads -- "GET presigned URL" --> Source[("Source storage")]
    Workers -- "one PUT per ZIP" --> BundleStore[("Bundle storage")]
    Workers -- "claim, complete, fail" --> Jobs[("Bundler PostgreSQL<br/>bundle_jobs")]
    Scan -- "pending, or lock expired" --> Jobs
    Heartbeat -- "extend the lock" --> Jobs
```

One bundle, from the worker's side:

```mermaid
sequenceDiagram
    participant Queue as Job queue
    participant Worker as Worker thread
    participant Jobs as Bundler PostgreSQL
    participant Heartbeat as Heartbeat thread
    participant Download as Download threads<br/>(8, shared)
    participant Source as Source storage
    participant Disk as Bundler disk
    participant BS as Bundle storage

    Queue->>Worker: a bundle id
    Worker->>Jobs: claim it, if pending or its lock has expired
    alt another instance holds it
        Note over Worker: skipped, and the queue place is spent
    else claimed
        Worker->>Heartbeat: start: extend the lock every third of its length, and at least every 5 min
        Worker->>Disk: a staging folder and an empty ZIP
        Worker->>Download: the first 4 files
        loop until every file is in the ZIP
            Download->>Source: GET the file (up to 3 tries, 500 ms apart, a 4xx other than 408 or 429 is final)
            Download->>Disk: write it to its own staging file
            Download-->>Worker: whichever file finishes first
            Worker->>Download: the next file, if any
            Worker->>Disk: copy the staged file into the ZIP (deflate), delete the staged file
        end
        Worker->>BS: PUT the ZIP (one request)
        Worker->>Jobs: complete, with the object key, if this instance still holds the claim
        Worker->>Heartbeat: stop
    end
    Note over Worker,Download: A file that fails all its tries fails the bundle: the other downloads are cancelled, the ZIP is deleted, the job is marked failed
```

What follows from this, run (R) or read from the code (C):

- Each bundle has at most 4 files downloading; the next starts as soon as one finishes (R). The 8
  download threads are shared: three bundles sent together had 8 files open between them, 4 each, and
  24 one-second files took 3 s (R). With 5 bundles running, 20 downloads want 8 threads; the rest wait
  in the download pool's queue, which has no limit (C).
- Files go into the ZIP in the order their downloads finish, not the order the user chose (R). Only the
  bundle's worker thread writes its ZIP, and it compresses each file as it copies it in (R).
- Each file's bytes are written to disk twice (staged, then into the ZIP), and the ZIP is read again for
  the upload (C). On Nomad the disk is an NFS volume shared by the instances.
- After the upload the ZIP stays on the bundler's disk (R) until retention deletes it, the stored copy
  and the job row, 168 hours after the bundle finished (C).
- Every instance's claim scan queues up to 20 pending jobs every 5 s, including ones another instance has queued; the
  claim decides which runs it, and the others' queue places are spent (C). A job whose instance stops is
  picked up when its lock expires: 600 s by default, 7,200 s on Nomad (C).
- The source URLs expire 2 hours after the backend issued them. A bundle that waits longer than that in
  a queue gets 403s, which are final, and fails (C).

## Uploading one file

When several files are picked, the browser uploads them one after another, each like this.

```mermaid
sequenceDiagram
    actor User
    participant Frontend
    participant Backend
    participant Enforcer as Policy manager<br/>(in memory)
    participant DB as PostgreSQL
    participant S3

    User->>Frontend: Upload a file into a folder
    Frontend->>Backend: POST /tree/files/upload/init {folder_id, filename}
    Backend->>DB: the folder, to build the key
    Backend->>Enforcer: validate_policy(bucket/key, write)
    Backend->>DB: a file at that key?
    alt complete file exists
        Backend-->>Frontend: 409
    else
        Backend->>DB: insert or update the file row as pending
        Backend->>Backend: presign a PUT URL (15 min)
        Backend-->>Frontend: file_id, url
        Frontend->>S3: PUT the bytes
        Frontend->>Backend: POST /tree/files/upload/complete {file_id}
        Backend->>DB: the file row
        Backend->>Enforcer: validate_policy(bucket/key, write)
        Backend->>S3: HEAD the object
        Backend->>DB: mark the file complete, with size and ETag
        Backend->>DB: mark its folders complete
        Backend-->>Frontend: ok
    end
```

## Uploading a folder

```mermaid
sequenceDiagram
    actor User
    participant Frontend
    participant Backend
    participant Enforcer as Policy manager<br/>(in memory)
    participant DB as PostgreSQL
    participant S3

    User->>Frontend: Upload a folder into a folder
    Frontend->>Backend: POST /tree/folders/upload/init {parent_id, files: [relative_path]}
    Backend->>DB: the parent folder
    Backend->>Enforcer: validate_policy(parent folder, write)
    Note over Backend,Enforcer: One check for the whole upload
    Backend->>DB: any of these keys already complete?
    alt conflict
        Backend-->>Frontend: 409
    else
        loop each file
            Backend->>DB: create missing folders, insert or update the file row (pending), commit
            Backend->>Backend: presign a PUT URL (2 h)
        end
        Backend-->>Frontend: one URL per file
        Frontend->>S3: PUT the files, 6 at a time
        Frontend->>Backend: POST /tree/folders/upload/complete {file_ids}
        Backend->>DB: the file rows
        loop each file
            Backend->>Enforcer: validate_policy(bucket/key, write)
            Backend->>S3: HEAD the object (unless FOLDER_UPLOAD_SKIP_HEAD_CHECK)
        end
        Backend->>DB: mark the files complete (one update)
        loop each folder touched
            Backend->>DB: mark it and its parents complete
        end
        Backend-->>Frontend: completed, failed
    end
```

The URLs are issued after the one check on the parent folder; the check on each file comes after its
bytes are already in storage.

## Storage events

Storage reports each object created or removed. A worker brings the database in line, so files placed
on storage by other means also appear in the tree. Read from the code: no storage events arrived in the
local run.

```mermaid
sequenceDiagram
    participant S3
    participant Backend
    participant DB as PostgreSQL
    participant Worker as Storage events worker

    S3->>Backend: POST /object-storage/events (shared secret)
    Backend->>DB: one pending storage_events row per record
    loop every 5 s, up to 1,000 events, oldest first
        Worker->>DB: pending events
        alt object created
            Worker->>S3: HEAD the object
            Worker->>DB: create missing folders, insert or update the file row as complete
        else object removed
            Worker->>DB: delete the file row
        end
    end
```

The worker checks no policies: it records what is in storage.

## Deleting

The browser sends one request per ticked item, one after another.

```mermaid
sequenceDiagram
    actor User
    participant Frontend
    participant Backend
    participant Enforcer as Policy manager<br/>(in memory)
    participant DB as PostgreSQL
    participant S3

    User->>Frontend: Delete the ticked items
    alt a file
        Frontend->>Backend: DELETE /tree/files/{id}
        Backend->>DB: the file row (status complete)
        Backend->>Enforcer: validate_policy(bucket/key, delete)
        Backend->>S3: delete the object
        Backend->>DB: delete the row
        Backend-->>Frontend: deleted
    else a folder
        Frontend->>Backend: DELETE /tree/folders/{id}?bucket=
        Backend->>DB: the folder (the root is refused)
        Backend->>Enforcer: validate_policy(folder, delete)
        Note over Backend,Enforcer: One check, on the folder only
        loop 1,000 keys at a time
            Backend->>S3: list the objects under the folder's prefix
            Backend->>S3: delete them
        end
        Backend->>DB: delete the subtree's file and folder rows
        Backend-->>Frontend: deleted
    end
```

Since a check on a folder passes for anyone holding the action on something inside it, a `delete`
policy on one file is enough to delete its whole folder.

## Policy management

Administrators, and managers of a project for its instances, manage policies on the Policies page.

```mermaid
sequenceDiagram
    actor Admin
    participant Frontend
    participant Backend
    participant Keycloak
    participant Enforcer as Policy manager<br/>(in memory)
    participant Mongo as MongoDB<br/>casbin_rule
    participant S3 as Storage
    participant DB as PostgreSQL

    Note over Backend,Mongo: When the backend process starts
    Enforcer->>Mongo: load every policy row

    Admin->>Frontend: Create a policy
    Frontend->>Backend: POST /policies/ {username, instance_name, resource, action}
    Backend->>Backend: resource must compile as a regular expression
    Backend->>Keycloak: the user's id
    opt a manager, not an admin
        Backend->>Keycloak: may they manage this instance?
    end
    Backend->>Keycloak: the user, to check they exist
    Backend->>S3: list the buckets of every instance
    loop each bucket
        Backend->>DB: its root folder row, created if missing
    end
    Backend->>Enforcer: add_policies, then add_policy
    Enforcer->>Enforcer: already in the list? (scan)
    Enforcer->>Mongo: insert the row
    Backend-->>Frontend: 201
    Frontend->>Backend: GET /policies/ (reload the list)
    Backend->>Enforcer: the policies (scan of the list)
    loop each user with a policy
        Backend->>Keycloak: their username
    end
    Backend-->>Frontend: policies

    Admin->>Frontend: Delete a policy
    Frontend->>Backend: DELETE /policies/ {user_uuid, instance_uuid, resource, action}
    Backend->>Enforcer: remove_filtered_policy
    Enforcer->>Enforcer: rebuild the list without it
    Enforcer->>Mongo: delete the matching rows
    Backend-->>Frontend: 200
```

Each backend process keeps its own list. A policy created or deleted through one process isn't seen by
another until that process restarts. Researchers see their own policies with `GET /policies/me`, a scan
of the same list.

The list is loaded by Casbin's line reader, which treats `[` and `(` as opening a group. A stored path
with one left unclosed, such as `study/a\[b` (a valid regular expression), loads as three fields
instead of four, and from then on every storage check fails with an error, for every user. A policy
saved while the process runs works until the next restart.

## Cost of each operation

P is the number of policies in the system, everyone's, not just the user's. Timed in the backend
image with 1,000 to 100,000 policies, both kinds of check grow in step with P:

| Check | Cost |
| --- | --- |
| Tree check (`get_allowed_actions`) | about 0.8 µs × P (8 ms at 10,000) |
| Storage check, denied | about 2.8 µs × P (28 ms at 10,000) |
| Storage check, allowed | from 0.1 ms up to 2.8 µs × P: it stops at the first policy that allows, and a newer policy sits later in the list |

Counts for each operation, from the recorded runs (small tree: 21 files; large: 652 files):

| Operation | Policy checks | SQL statements | Calls out | Grows with |
| --- | --- | --- | --- | --- |
| Browse the top level | one per bucket root | 1, plus up to 2 per allowed root | list buckets | buckets |
| Open a folder | 1 + one per child (3 and 33) | 3, plus up to 2 per allowed child folder | list buckets | children |
| Search | one per bucket root, then one per folder and file inside allowed folders (19 and 62) | 1, plus 2 per allowed bucket, which return every folder and file in it | list buckets | visible folders and files |
| Download one file | 1 | 1 | none (the URL is signed locally) | |
| Download folders | one per file under them, including files the user can't read (bucket root: 21 and 652) | 1 per ticked folder, +1 | list buckets; bundler | files under the folders |
| Bundle status, download link | 0 | 0 | bundler | polled every 2 s |
| Upload one file | 2 | 8 | HEAD the object | |
| Upload a folder of N files | N + 1 (5 and 21) | about 5 per file (31 and 111) | HEAD per file | N |
| Delete a file | 1 | 2 | delete the object | |
| Delete a folder | 1, whatever its size | 4 | list and delete, per 1,000 objects | objects in it (storage calls only) |
| Create a policy | 0 (a duplicate scan) | one per bucket of every instance | list buckets per instance; Keycloak 2 | buckets |
| List policies | 0 (one scan) | 0 | Keycloak, one per user with a policy (8; 208 with 200 more users) | users |
| List my policies, delete a policy | 0 (one scan) | 0 | | |

Every check is multiplied by P, so the operations that check per child or per file carry it. For
example, at 10,000 policies (arithmetic from the figures above, not measured): opening a folder with
100 children spends about 0.8 s on checks; a search where the user can see 5,000 files about 40 s;
downloading a bucket root with 10,000 files the user mostly can't read up to about 280 s. The number
of policies in production wasn't available for this page.

## Routes with no caller in the frontend

- `GET /tree/files/{file_id}/download-url`: one file's presigned GET URL (15 min) after a `read` check.
- `GET /tree/root` and `GET /tree/{folder_id}`: a bucket's root, and a folder's children after one
  `read` check on the folder, with no check on each child. `GET /tree/root` creates the root row if
  it's missing.
- `POST /tree/folders` and `POST /tree/folders/ensure-path`: create folders after a `write` check on the
  parent.

## Storage Instance Creation

Not reviewed against the code in the December 2026 update.

Admin creating a new storage instance.

```mermaid
sequenceDiagram
    actor Admin
    participant Frontend
    participant Backend
    participant Casbin
    participant InstanceMgr
    participant S3Agent
    participant PolicyMgr

    Admin->>Frontend: Fill Instance Form<br/>(name, bucket, credentials)
    Frontend->>Backend: POST /api/admin/instances/<br/>Bearer {token}<br/>{flavour: "s3", config: {...}}

    Backend->>Backend: Validate Admin Token
    Backend->>Casbin: enforce(admin_id, admin, create_instance)
    Casbin->>Backend: true (ALLOW)

    Backend->>Backend: Generate instance_uuid<br/>uuid5(NAMESPACE_DNS, name)

    Backend->>S3Agent: Validate Configuration<br/>(test connection)

    S3Agent->>S3Storage: list_buckets()<br/>(test credentials)

    alt Connection Valid
        S3Storage->>S3Agent: Bucket List
        S3Agent->>Backend: Configuration Valid

        Backend->>InstanceMgr: create_instance()<br/>(uuid, name, config, agent)

        InstanceMgr->>InstanceMgr: Add to Instances List
        InstanceMgr->>InstanceMgr: Save Config JSON<br/>(configs/{uuid}.json)

        Backend->>PolicyMgr: add_policy()<br/>(admin_id, instance_uuid, .*, admin)

        PolicyMgr->>Casbin: Add Policy Rule
        Casbin->>PolicyMgr: Policy Added

        Backend->>Frontend: 201 Created<br/>{instance_uuid, name}
        Frontend->>Admin: Instance Created

    else Connection Invalid
        S3Storage->>S3Agent: 403 Forbidden
        S3Agent->>Backend: Invalid Credentials
        Backend->>Frontend: 400 Bad Request<br/>Invalid S3 configuration
        Frontend->>Admin: Error Message
    end
```

## Storage Instance Deletion

Admin deleting a storage instance and associated policies.

```mermaid
sequenceDiagram
    actor Admin
    participant Frontend
    participant Backend
    participant Casbin
    participant InstanceMgr
    participant PolicyMgr

    Admin->>Frontend: Click Delete Instance
    Frontend->>Backend: DELETE /api/admin/instances/{uuid}<br/>Bearer {token}

    Backend->>Backend: Validate Admin Token
    Backend->>Casbin: enforce(admin_id, admin, delete_instance)
    Casbin->>Backend: true (ALLOW)

    Backend->>InstanceMgr: get_instance_by_uuid(uuid)
    InstanceMgr->>Backend: Instance Details

    Backend->>PolicyMgr: get_instance_policies(uuid)
    PolicyMgr->>Backend: Policy List[]

    Note over Backend: Confirm policies will be removed

    Backend->>InstanceMgr: delete_instance(instance)
    InstanceMgr->>InstanceMgr: Remove from Instances List
    InstanceMgr->>InstanceMgr: Delete Config File<br/>(configs/{uuid}.json)

    Backend->>PolicyMgr: remove_policies(policy_list)
    PolicyMgr->>Casbin: Remove Policy Rules
    Casbin->>PolicyMgr: Policies Removed

    Backend->>Frontend: 200 OK<br/>Instance deleted
    Frontend->>Admin: Success Message
```

---

## Storage Agent Operations

### Supported Operations

| Operation | S3 Agent | Dummy Agent | Description |
|-----------|----------|-------------|-------------|
| `fetch_all_buckets()` | ✅ S3 list_buckets | ✅ Mock list | The buckets the tree shows |
| `generate_access_link()` | ✅ Presigned GET or PUT URL | — | Download and upload URLs |
| `get_object_metadata()` | ✅ S3 HEAD | — | Size and ETag when an upload completes |
| `delete_object()`, `delete_objects()` | ✅ S3 delete, 1,000 keys per call | ✅ Mock (one object) | Deletes |

### Presigned URL Security

**S3 Presigned URLs include:**
- AWS Access Key ID (in query params)
- Signature (HMAC-SHA256 of request)
- Expiration timestamp
- Specific operation (GET/PUT/POST)
- Resource path (locked to specific object)

**Validation by S3:**
1. Check signature matches request
2. Verify not expired
3. Confirm operation matches
4. Validate resource path

---

## Access Control Patterns

On `development` a policy path is a regular expression, matched with `regexMatch`.

### Pattern 1: User-Level Access
```
p, user_uuid, instance_uuid, .*, read
```
User can read all files in the instance.

### Pattern 2: Resource-Level Access
```
p, user_uuid, instance_uuid, data/project1/.*, read
```
User can only read files in `data/project1/` folder.

### Pattern 3: Operation-Level Access
```
p, user_uuid, instance_uuid, data/shared/.*, read
p, user_uuid, instance_uuid, data/uploads/.*, write
```
User can read from `shared` but only write to `uploads`.

### Pattern 4: Admin Access
```
p, admin_uuid, instance_uuid, .*, admin
```
Admin has full control (read, write, delete, manage).

---

**Last Updated:** 2026-12-04
