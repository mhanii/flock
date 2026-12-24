"""Exit codes shared by every Flock command and gate (docs/CONTRACT.md, section 5)."""

PASS = 0
FAIL = 1
STALLED = 2
ABORTED = 3
BUDGET_EXCEEDED = 4
DEPENDENCY_MISSING = 5

BY_VERDICT = {"PASS": PASS, "SKIPPED": PASS, "FAIL": FAIL, "ESCALATE": STALLED, "ABORT": ABORTED}
