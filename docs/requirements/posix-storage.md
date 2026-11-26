# POSIX storage requirements

*These pages are generated: to change a requirement, ask Patrick Mahon.*

Testable requirements for working with files held on connected POSIX machines through the portal. The access rules themselves are in [access-control.md](access-control.md) and apply here unchanged; this register holds only what is specific to POSIX machines. How each one is met is in the decision log.

**Status:** *settled* (agreed; tests required), *proposed* (awaiting a functional decision), *open* (not yet decided; no tests yet).

| ID | Requirement | Status |
|----|-------------|--------|
| <a id="px-1"></a>PX-1 | Through the portal, a user can browse, download and upload files held on a connected POSIX machine. | settled |
| <a id="px-2"></a>PX-2 | Through the portal, a user can delete files held on a connected POSIX machine. | settled |
| <a id="px-3"></a>PX-3 | A request gets the same answer on a POSIX machine as on object storage: the same access rules, refusals and listings. | settled |
| <a id="px-4"></a>PX-4 | Identifiable data is held on the INN and ImageTech machines and scrubbed there; only scrubbed data leaves. A file leaves a machine through the portal only if the conditions attached to it allow. | settled |
| <a id="px-5"></a>PX-5 | An interrupted download resumes rather than restarts. | settled |
| <a id="px-6"></a>PX-6 | A file appears at its path only when it has been wholly uploaded, and an upload never replaces an existing file. A file only partly received is never shown and is removed. When an upload of several files stops partway, the files wholly received stay, and the user is told how many of the upload's files arrived and which did not, so they never have to check file by file ([NT-1](notifications.md#nt-1)). An interrupted file upload resumes rather than restarts. | open |
| <a id="px-7"></a>PX-7 | File contents move directly between the user and the machine, not through the portal's servers. | settled |
| <a id="px-8"></a>PX-8 | It works on a machine where INN has no administrator access. Where INN has it, it is used only where another requirement needs it. | proposed |
| <a id="px-9"></a>PX-9 | On each machine, its system administrators and project managers manage direct access to the governed files by hand; the portal governs only access through itself. | proposed |
| <a id="px-10"></a>PX-10 | Each access to identifiable data on a machine is recorded on that machine: who, which file, when, and which operation. Administrators, and the data owner for their own data, can read the records in the portal, alongside the portal's own records ([AC-9](access-control.md#ac-9)). | open |
| <a id="px-11"></a>PX-11 | A file added, changed or deleted on a machine, directly or through the portal, shows in the portal within two days at most; it need not show at once. Someone who uploads through the portal is told when the upload has been received ([NT-1](notifications.md#nt-1)). | open |
| <a id="px-12"></a>PX-12 | Identifiable data moves between the INN and ImageTech machines through the portal, by download and upload, and by staff outside the portal. Moving it directly from one machine to the other is for later, not this release. Each machine has a staging area and a pipeline-outputs area, with written rules for its administrators on which direct changes the portal handles and which carry no guarantees. | open |
| <a id="px-13"></a>PX-13 | A user can download several files at once as one archive, and an interrupted download resumes rather than restarts. | settled |
| <a id="px-14"></a>PX-14 | Downloading several files leaves no copy of them anywhere but the machine: nothing is built ahead or kept afterwards. | proposed |
| <a id="px-15"></a>PX-15 | An upload of a study-sized file (100 GB or more) completes through the portal, however long it takes. | settled |
