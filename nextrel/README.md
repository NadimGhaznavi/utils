# Next Rel

Run `/opt/dev/utils/nextrel/nextrel.py` directly on Linux with Python 3.10+.
The path bypasses the existing `nextrel` shell alias. Each invocation consumes
one name. For example, `name=$(/opt/dev/utils/nextrel/nextrel.py)` captures it.
Only the name goes to stdout. Check the exit status before using the result.

## Queue and recovery

Keep `release-codenames.txt` beside the command, one used name per line.
It must exist and contain your history. Names are 1–9 Unicode letters and
are compared case-insensitively. There are no remote history lookups.

`~/rels.md` starts with a blank line, `# Release names`, a dashed line and
consecutive rows like `| Y | Yew |` and `| Z | Zelkova |`. A missing, empty or
header-only queue starts a fresh A–Z batch. Fix malformed rows or history
conflicts manually. The command refuses to overwrite them.

After printing Z, the command requests a new random theme and validates
all 26 names. The first request sends no history. If a candidate has already
been used, one follow-up requests replacements with the exclusions for
those initials. If refill fails, Z is still issued successfully. The warning
goes to stderr and the next invocation retries before issuing A.

Invocations lock the history directory. Each file is replaced atomically.
Avoid manual edits during a run. A crash between writes or a broken pipe
can leave a name recorded before you see it. Check the last history line
and the first queue row before retrying. If they match, keep the history
entry and remove that row from the queue after checking.

## Codex

Only generation needs the Codex CLI on PATH and an existing ChatGPT
login. Check with `codex login status`. Tested with CLI 0.167.0.
The call runs in a temporary directory with read-only sandboxing,
ephemeral sessions and user configuration disabled. It requires ChatGPT
authentication and excludes API keys and endpoint overrides from the
child environment. The CLI cannot verify a Pro tier or restrict spending
to the included allowance. Check [ChatGPT usage and credits](https://help.openai.com/en/articles/11369540-using-codex-with-your-chatgpt-plan)
on the signed-in account.

`codex_call.py` is independent of release naming. Its frozen `Codex`
settings default to `gpt-6.3-astra`, low reasoning effort, low verbosity,
the model's normal context window and a 120-second subprocess timeout.
Set defaults on the instance or override them for a single call.

```python
from codex_call import Codex

client = Codex(timeout=90, context_window=None)
answer = client.ask("Give one short example of alliteration.", effort="medium")
```

Pass `schema=...` for decoded JSON. Validate the returned data in the caller.
Run `python3 -B -m unittest -v` from this directory for offline tests with
a stub CLI and temporary files.
