<!-- Adapted from the skill diagnosing-bugs by Matt Pocock (MIT), https://github.com/mattpocock/skills, commit 688f28b. Shortened, and without the steps that wait for a person. -->
# Diagnosing a bug

**1. Build a loop that goes red.** Before any theory, get one command, already run at least once, that fails because of this bug and will pass when it is fixed. If you are reading code to build a theory and this command does not exist yet, stop: that is the mistake these rules prevent. In roughly this order: a failing test; an HTTP request to a local server; the CLI with a fixture; a headless browser; a recorded request or log played back; a small harness around the function; random inputs; `git bisect run`, in a temporary clone; the same input through two versions.
- It must show the exact symptom that was described, not another failure nearby.
- Make it fast (seconds) and deterministic: fix the clock, the random seed, the files, the network.
- If it fails only sometimes, raise the rate: repeat it 100 times, in parallel, under load.
- If you cannot build it, do not guess a fix. Answer `question`: what you tried, and what a person could give you (a log, an input, access).

**2. Make it small.** Remove inputs, callers, config and steps one at a time, and run it again after each cut, until everything left is needed for the failure.

**3. Three to five causes, most likely first.** Each one with a prediction: "if X is the cause, changing Y makes it disappear". Without a prediction it is not a cause yet.

**4. Test one at a time.** One probe per prediction, one change at a time. A debugger or a few logs at the boundary, never logs everywhere. Mark temporary logs with one prefix, such as `[DEBUG-a4f2]`. If the problem is speed, measure first, then bisect.

**5. Test first, then the fix.** Turn the small case into a test where the real pattern happens, see it fail, fix the cause, see it pass, and run the loop of step 1 on the original case. If no test can reach the real pattern, say so in `summary`.

**6. Clean up.** Search for your prefix and remove the temporary logs and prototypes. In `summary`, say what the cause was.

Keep secrets out of what you print and out of the fixtures.
