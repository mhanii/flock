# The fix of a bug

- Is the cause fixed, or only where it showed? Look at the other callers of the same code.
- Would the new test fail without the fix, and for the reason that was described? A test that passes both ways is P1.
- Temporary logs, prototypes or `[DEBUG-` left behind are P1.
