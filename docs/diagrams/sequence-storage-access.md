# Storage Access Diagrams

How each storage operation runs today, step by step, from the code on `development`. Every route sits
under `/api`; the tree and storage routes under `/api/tree`.

## Steps every request shares

Every request below first decodes the user's token, looks up the user's id in Keycloak, and looks up
the storage instance in MongoDB. The diagrams leave these out.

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
    Backend->>DB: the ticked files (status complete)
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
on storage by other means also appear in the tree.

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

    Note over Backend,Mongo: When the backend process starts
    Enforcer->>Mongo: load every policy row

    Admin->>Frontend: Create a policy
    Frontend->>Backend: POST /policies/ {username, instance_name, resource, action}
    Backend->>Backend: resource must compile as a regular expression
    Backend->>Keycloak: the user's id
    opt a manager, not an admin
        Backend->>Keycloak: may they manage this instance?
    end
    Backend->>Enforcer: add_policy
    Enforcer->>Enforcer: already in the list? (scan)
    Enforcer->>Mongo: insert the row
    Backend-->>Frontend: 201
    Frontend->>Backend: GET /policies/ (reload the list)
    Backend->>Enforcer: the policies (scan of the list)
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
