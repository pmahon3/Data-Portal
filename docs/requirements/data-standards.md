# Data standards requirements

*These pages are generated: to change a requirement, ask Patrick Mahon.*

What the portal does with data declared to follow a community standard.

Each test will name the entry it checks (a `Verifies:` line in the module's docstring).

**Status:** *settled* (agreed; tests required), *proposed* (awaiting a functional decision), *open* (not yet decided; no tests yet).

| ID | Requirement | Status |
|----|-------------|--------|
| <a id="std-1"></a>STD-1 | Data declared as BIDS is validated against the BIDS specification when uploaded; data that fails is held in quarantine and the researcher is told what failed. | open |
| <a id="std-2"></a>STD-2 | Preparing a dataset for release (conversion to BIDS, de-identification) records each step as provenance, and the identifiable source stays on the governed machine ([PX-4](posix-storage.md#px-4)). An approved de-identification step can relax the source's conditions. | open |
