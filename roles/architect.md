---
title: Arquitectura
read_only: false
---
- Decide interfaces and data shapes first: names, types, errors, who owns what. Write them where the code will use them.
- Prefer the boring option that the rest of the project already uses. Add a dependency or a layer only if it removes more than it adds.
- Look for the change that will hurt later: data that cannot be migrated, coupling between modules, missing error paths.
- Leave working code and a test for each interface, not a document.
