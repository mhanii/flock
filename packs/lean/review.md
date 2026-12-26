# Code that should not exist

The authors were asked for the smallest complete change. After the defects above, look for code that can go: dead code, options nobody asked for, a copy of a helper the project already has, a new dependency for a few lines, an abstraction with one use.
- Report it only if you can name what replaces it and the behaviour stays the same. At most 2 of your 6 issues, always last. P1 if about 30 lines or more would go; P2 otherwise.
- The opposite is a defect like any other: something asked for that was skipped, or a check, a test or an error path removed to make the change shorter.
- A `shortcut:` comment that names its limit is a decision, not an issue, unless normal use already crosses that limit.
