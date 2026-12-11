# Policy Management

Policy management controls which user can perform an action on a storage
resource.

## Policy fields

| Field | Meaning |
| --- | --- |
| Username | User receiving the permission. |
| Instance | Storage instance containing the resource. |
| Resource | Bucket, folder, subtree pattern, or exact file path. |
| Action | `read`, `write`, `delete`, or `admin`. |

Resource paths are `bucket/path/file.txt` for one file, `bucket/folder/*` for what is directly in a
folder, `bucket/folder/**` for a folder and everything in it at any depth, `**` for everything, or
any other glob pattern: `bucket/folder/*.nii` for every `.nii` file directly in a folder,
`bucket/folder/**/*.nii` at any depth, `study/sub-*/anat/*` for the same folder in every participant.
`*` is any characters inside one name, hidden names included, never a `/`; `**` is any number of
folders and is written as a whole part of the path. `?` is any one character and `[12]` one of those
listed, in every path. A permission reaches only the depth it is written to: a subfolder that
`bucket/folder/*` matches is shown, and nothing inside it is granted. The bucket is named in full. A
path with a comma, an unmatched bracket, or an empty, `.` or `..` part is refused. A user can open
only the folders that lead to something one of their policies covers.

## Page flow

1. Load the storage instances available to the current user.
2. Load the policies the current user is allowed to manage.
3. Create a policy from a username, instance, resource, and action.
4. Refresh the policy table after a successful change.

Deleting a policy requires confirmation.

## API calls

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/api/instances/` | Populate the storage-instance list. |
| `GET` | `/api/policies/` | List manageable policies. |
| `POST` | `/api/policies/` | Create a policy. |
| `DELETE` | `/api/policies/` | Delete a policy. |

The frontend displays friendly usernames and instance names. Policy deletion
currently sends the policy's user UUID, instance UUID, resource, and action back
to the API.

## Authorization

Administrators and project managers can reach the management interface. The
backend determines which instances and policies they may view or change. A
visible form is not proof that a submitted policy is allowed.

Keycloak roles and Casbin policies have different purposes:

- Keycloak controls identity and coarse interface access.
- Casbin controls resource-level permissions.

## Main source file

| Purpose | File |
| --- | --- |
| Page, form, table, and API calls | `frontend/src/components/admin_page/policy_management/index.js` |
