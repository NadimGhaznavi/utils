# Next Rel

Run `/opt/dev/utils/nextrel/nextrel.py` directly on Linux with Python 3.10+.
The path bypasses the existing `nextrel` shell alias. Each invocation consumes
one name. For example, `name=$(/opt/dev/utils/nextrel/nextrel.py)` captures it.
Only the name goes to stdout. Check the exit status before using the result.

### Show metrics during a refill

```bash
name=$(/opt/dev/utils/nextrel/nextrel.py --metrics)
```

This captures just the name. Each Codex attempt prints one formatted JSON
object to stderr, including any replacement request or failed attempt.
The flag makes no extra requests. A local queue read prints no metrics.
To save the diagnostic stream, use
`/opt/dev/utils/nextrel/nextrel.py --metrics 2>nextrel.stderr` instead.
Each invocation consumes a name on success. Regular error messages share
stderr, so the stream can contain several objects and plain text.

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

### One transaction per call

```python
from codex_call import Codex, CodexError

client = Codex(timeout=90)
try:
    result = client.ask("Give one example of alliteration.", effort="medium")
except CodexError as exc:
    print(exc.metrics.error_type, exc.metrics.total_tokens)
    raise

print(result.response)
m = result.metrics
print(m.total_tokens, m.reasoning_output_tokens, m.duration_ms)
```

With `schema=...`, `response` holds decoded JSON. Otherwise it holds text.
`json_decoded` is true or false when decoding was attempted and `None`
otherwise. A successful call means the wrapper obtained a usable final
message. The caller checks the schema and domain rules and decides on retries.

Set `log_path="calls.jsonl"` on the client or one call to append a metrics
record even on failure. Logging is off by default. An unwritable path sets
`metrics.log_failed` and never triggers a retry. The record includes the
UTC start time, CLI thread ID when available, requested settings, exit codes,
timeout status and error category. It omits prompts, answers, credentials,
raw events and error messages. Sizes count characters and UTF-8 bytes of
the prompt and trimmed final message before JSON decoding.

- `duration_ms` measures elapsed time through cleanup, excluding logging.
  `auth_duration_ms` and `exec_duration_ms` time each subprocess separately.
  Effective `output_tokens_per_second` uses the full execution time.
- `total_tokens` adds input and output once. Cached input, cache writes
  and reasoning are reported separately and never added again.
  `uncached_input_tokens` subtracts cached input from input.
  `cache_hit_percent` divides cached input by input, and `reasoning_percent`
  divides reasoning by output, both scaled to 100.
- Missing or invalid counts and ratios with zero denominators are `None`
  (JSON `null`). Zero tokens is a valid measurement. `usage_complete`
  requires all five counts. A total can still be known with missing detail.
  Malformed event lines are counted and do not invalidate a good reply.

For an experiment, include every attempt, even failed calls and rejected
answers. Sum known totals and count missing totals separately. Treat the
sum as incomplete if any are missing. Track accepted answers and budget
limits in the caller. Token counts do not measure exact Pro spending.

Run `python3 -B -m unittest -v` from this directory for offline tests with
a stub CLI and temporary files.
