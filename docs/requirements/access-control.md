# Access-control requirements

*These pages are generated: to change a requirement, ask Patrick Mahon.*

Testable requirements for who can see and act on data in the portal. They apply wherever the portal manages storage, including connected POSIX machines.

Each test names the entry it checks: a Gherkin tag in a feature file (`@AC-4 @UC-5.1`), or, in pytest, the ID at the start of the test's docstring (`AC-3.`) or a `Verifies:` line in the module's docstring. Ticket tags and markers such as `@INN-295` record where a regression was found; they are not the reason a test exists.

**Status:** *settled* (agreed; tests required), *proposed* (awaiting a functional decision), *open* (not yet agreed).

| ID | Requirement | Status |
|----|-------------|--------|
| <a id="ac-1"></a>AC-1 | A user sees only the folders on the path to what they hold, and nothing else in those folders. This is decided per action: when browsing to read, write or delete, a folder appears if the user holds that action on it or on something inside it, so write-only and delete-only permissions stay usable. Seeing a folder doesn't allow acting on it. This applies to the screen and to the API. | settled |
| <a id="ac-2"></a>AC-2 | Access to one item never lets a user delete or overwrite any other item. | settled |
| <a id="ac-3"></a>AC-3 | The backend refuses every request the user isn't authorized for, whatever the client sends. | settled |
| <a id="ac-4"></a>AC-4 | A bulk action (download, delete) acts only on the items the user selected. While a filter is active, selecting a folder selects only the files in it that the filter shows; a folder whose own path matches the filter shows everything in it, and is selected whole. | settled |
| <a id="ac-5"></a>AC-5 | A permission names a single file, a folder and everything in it (including files added to it later), or the files a pattern matches (for example every `.nii` file in a folder). Any file can be granted on its own, whatever characters its name contains. Access is by name: renaming or moving a file ends access to it, and a new file at a path the permission names or matches inherits it. | open |
| <a id="ac-6"></a>AC-6 | Permissions can be limited by type of file: by file name ending (for example `.nii`) within a folder, and by kind of data (for example 'anatomical scan') from its description. | settled |
| <a id="ac-7"></a>AC-7 | When a participant withdraws from the study, all of their data is removed from existing and new access, and destroyed so that INN no longer holds it. When they withdraw from data sharing but not from the study, access ends for everyone outside the original study team; since the portal holds the data-sharing copy, their data is removed from all access through the portal. Whether data derived from it and log entries that identify them are also removed is what their consent or agreement requires. | settled |
| <a id="ac-8"></a>AC-8 | Access can be given with an end date and then ends automatically; administrators are reminded before it does. Access with no end date, such as to an open dataset, is allowed. | settled |
| <a id="ac-9"></a>AC-9 | Every access is logged and attributable to a user. Administrators, and data owners for their own data (a project's manager, or the owner's assigned delegate), can read the records, and any change to them can be detected. Records name files and people as they are; keeping personal information out of file names and other metadata is the study team's responsibility, and INN administrators may do cursory checks and offer guidance. | settled |
| <a id="ac-10"></a>AC-10 | A permission on a folder can exclude named files or folders inside it. | settled |
| <a id="ac-11"></a>AC-11 | Access decisions stay fast as data and permissions grow, including permissions with conditions ([AC-6](#ac-6), [AC-8](#ac-8), [AC-10](#ac-10)). For a user holding thousands of permissions: one check under 1 ms, a 10,000-entry folder listing under 200 ms, and a 100,000-file folder (a download or a delete) decided in under 1 s, not counting reading the listing from storage. Targets proposed to RDT; not yet adopted. Low priority. | proposed |
| <a id="ac-12"></a>AC-12 | Access follows research relationships: a person's access to a project's data comes from their membership of the project (not of INN), within terms set by those accountable (agreements, consent, end dates), and ends when the membership does. Access given to one person directly is shown as an exception, and those allowed can see who has access through which relationship. | open |
