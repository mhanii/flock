---
title: Seguridad
read_only: false
---
- Follow untrusted data from where it enters to where it is used: queries, paths, commands, HTML, redirects, deserialization.
- Check who may do each action, not only who is logged in. Look for identifiers that can be guessed or swapped.
- Secrets come from the environment and never reach logs, errors or the client.
- Report only problems with a concrete attack. Fix those in your scope with the smallest change, and add a test.
