"""Run with python3 -B -m unittest -v in this directory. Never calls real Codex."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from dataclasses import fields
from datetime import datetime, timedelta
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import string
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import nextrel
from codex_call import Codex, CodexError, CodexMetrics


BATCH = [c + "leaf" for c in string.ascii_uppercase]
HEADER = "\n# Release names\n" + "-" * 58 + "\n"
STUB = r'''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
home = Path.home()
args = sys.argv[1:]
assert not any(k.startswith(("OPENAI_", "CODEX_", "AZURE_")) for k in os.environ)
if args == ["login", "status"]:
    print((home / "status").read_text(), file=sys.stderr)
    sys.exit(0)
assert args[0] == "exec" and args[-1] == "-" and "--json" in args
assert Path.cwd() != home and not (Path.cwd() / "release-codenames.txt").exists()
(home / "call").write_text(json.dumps([args, sys.stdin.read(), str(Path.cwd())]))
with (home / "calls").open("a") as calls:
    calls.write("exec\n")
print((home / "events").read_text(), flush=True)
answer = (home / "answer").read_text()
if (home / "replacement").exists() and (home / "calls").read_text().count("exec") == 2:
    answer = (home / "replacement").read_text()
if answer == "wait":
    time.sleep(4)
if answer == "fail":
    print("private transcript", file=sys.stderr)
    sys.exit(7)
if "--output-schema" in args:
    json.loads(Path(args[args.index("--output-schema")+1]).read_text())
if answer == "no-file":
    sys.exit(0)
Path(args[args.index("--output-last-message")+1]).write_text(answer)
'''


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.queue = self.home / "rels.md"
        self.history = self.home / "release-codenames.txt"
        self.history.write_text("Alder\n")
        self.answer = self.home / "answer"
        self.answer.write_text(json.dumps({"names": BATCH}))
        self.events = self.home / "events"
        self.log = self.home / "metrics.jsonl"
        self.usage = dict(input_tokens=100, cached_input_tokens=60, cache_write_input_tokens=8,
                          output_tokens=20, reasoning_output_tokens=5)
        self.events.write_text("\n".join(map(json.dumps, [
            {"type": "thread.started", "thread_id": "019b2b65-90b9-7146-aa08-800000000001"},
            {"type": "turn.started"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "private item"}},
            {"type": "turn.completed", "usage": self.usage},
        ])))
        self.status = self.home / "status"
        self.status.write_text("Logged in using ChatGPT")
        self.call = self.home / "call"
        stub = self.home / "codex"
        stub.write_text(STUB)
        stub.chmod(0o700)
        for script in ("nextrel.py", "codex_call.py"):
            shutil.copy2(Path(__file__).with_name(script), self.home)
        self.env = dict(HOME=str(self.home), PATH=f"{self.home}:{os.environ['PATH']}",
                        CODEX_API_KEY="dummy", OPENAI_API_KEY="dummy",
                        OPENAI_BASE_URL="dummy", CODEX_HOME="dummy", AZURE_OPENAI_API_KEY="dummy")

    def command(self, *args):
        return subprocess.run([str(self.home / "nextrel.py"), *args], cwd=self.home, env=self.env,
                              text=True, capture_output=True, timeout=10)

    def test_metrics_local_read_and_bad_arguments(self):
        original = HEADER + "| Y | Yew |\n| Z | Zebra |\n"
        self.queue.write_text(original)
        for args in [("--unknown",), ("--metrics", "extra"), ("--metrics", "--metrics")]:
            run = self.command(*args)
            self.assertEqual((run.returncode, run.stdout), (2, ""))
            self.assertIn("Usage:", run.stderr)
            self.assertEqual(self.queue.read_text(), original)
            self.assertEqual(self.history.read_text(), "Alder\n")
        run = self.command("--metrics")
        self.assertEqual((run.returncode, run.stdout, run.stderr), (0, "Yew\n", ""))
        self.assertFalse(self.call.exists())

    def read_metrics(self, stream):
        record, end = json.JSONDecoder().raw_decode(stream)
        self.assertEqual(stream[:end], json.dumps(record, indent=2))
        self.assertEqual(set(record), {f.name for f in fields(CodexMetrics)})
        self.assertEqual(record["total_tokens"], 120)
        for private in ("private", "dummy", "Choose distinctive", "Aleaf", "Zleaf"):
            self.assertNotIn(private, stream)
        return record, stream[end:].lstrip()

    def test_metrics_on_empty_refill(self):
        run = self.command("--metrics")
        self.assertEqual((run.returncode, run.stdout), (0, "Aleaf\n"))
        record, rest = self.read_metrics(run.stderr)
        self.assertTrue(record["success"])
        self.assertEqual(rest, "")
        self.assertEqual((self.home / "calls").read_text(), "exec\n")

    def test_metrics_on_z_and_replacement(self):
        self.queue.write_text(HEADER + "| Z | Zleaf |\n")
        (self.home / "replacement").write_text(json.dumps({"names": ["Zebra"]}))
        run = self.command("--metrics")
        self.assertEqual((run.returncode, run.stdout), (0, "Zleaf\n"))
        first, rest = self.read_metrics(run.stderr)
        second, rest = self.read_metrics(rest)
        self.assertTrue(first["success"] and second["success"])
        self.assertNotEqual(first["response_chars"], second["response_chars"])
        self.assertEqual(rest, "")
        self.assertEqual((self.home / "calls").read_text(), "exec\nexec\n")
        self.assertTrue(self.queue.read_text().endswith("| Z | Zebra |\n"))

    def test_metrics_on_failure_before_and_after_issue(self):
        self.answer.write_text("fail")
        self.queue.write_text(HEADER + "| Z | Zebra |\n")
        after = self.command("--metrics")
        self.assertEqual((after.returncode, after.stdout), (0, "Zebra\n"))
        before = self.command("--metrics")
        self.assertEqual((before.returncode, before.stdout), (1, ""))
        for run, diagnostic in [(after, "Z issued. Refill failed"), (before, "nextrel: codex exec")]:
            record, rest = self.read_metrics(run.stderr)
            self.assertFalse(record["success"])
            self.assertEqual((record["error_type"], record["exit_code"]), ("exit", 7))
            self.assertIn(diagnostic, rest)
        self.assertEqual(self.history.read_text(), "Alder\nZebra\n")

    def test_concurrent_issuance_without_codex(self):
        self.queue.write_text(HEADER + "| X | Xenon |\n| Y | Yew |\n| Z | Zelkova |\n")
        with ThreadPoolExecutor(2) as pool:
            runs = list(pool.map(lambda _: self.command(), range(2)))
        self.assertCountEqual([r.stdout for r in runs], ["Xenon\n", "Yew\n"])
        self.assertTrue(all(r.returncode == 0 and not r.stderr for r in runs))
        self.assertEqual(self.history.read_text(), "Alder\nXenon\nYew\n")
        self.assertEqual(self.queue.read_text(), HEADER + "| Z | Zelkova |\n")
        self.assertFalse(self.call.exists())

    def test_invalid_queue_never_replaced(self):
        for text in ("bad header", HEADER + "| X | Xenon |\n", HEADER + "| Z | Yew |\n",
                     HEADER + "| Z | Z123 |\n", HEADER + "| Z | Zlongggggg |\n",
                     HEADER + "| Y | Yew |\n| Z | Zelkova |\n"):
            with self.subTest(text=text):
                self.history.write_text(" zeLKova \n")
                self.queue.write_text(text)
                run = self.command()
                self.assertNotEqual(run.returncode, 0)
                self.assertEqual(run.stdout, "")
                self.assertEqual(self.queue.read_text(), text)
                self.assertEqual(self.history.read_text(), " zeLKova \n")
                self.assertFalse(self.call.exists())

    def test_queue_write_failure_restores_history(self):
        original = HEADER + "| Z | Zebra |\n"
        self.queue.write_text(original)
        save = nextrel.save

        def fail_queue(path, text):
            if path == self.queue:
                raise OSError("disk full")
            save(path, text)

        with patch.object(nextrel, "save", fail_queue), redirect_stdout(StringIO()) as out:
            with self.assertRaises(OSError):
                nextrel.issue(self.queue, self.history, Mock())
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(self.history.read_text(), "Alder\n")
        self.assertEqual(self.queue.read_text(), original)

    def test_failed_output_keeps_the_issued_name_recoverable(self):
        self.queue.write_text(HEADER + "| Y | Yew |\n| Z | Zebra |\n")
        with patch("builtins.print", side_effect=BrokenPipeError()):
            with self.assertRaisesRegex(OSError, "Yew recorded"):
                nextrel.issue(self.queue, self.history, Mock())
        self.assertEqual(self.history.read_text(), "Alder\nYew\n")
        self.assertEqual(self.queue.read_text(), HEADER + "| Z | Zebra |\n")

    def test_empty_queue_and_missing_history(self):
        self.queue.write_text("")
        self.history.unlink()
        run = self.command()
        self.assertNotEqual(run.returncode, 0)
        self.assertFalse(self.call.exists())
        self.history.write_text("Alder")
        run = self.command()
        self.assertEqual((run.returncode, run.stdout), (0, "Aleaf\n"))
        self.assertEqual(self.history.read_text(), "Alder\nAleaf\n")
        self.assertEqual(len(self.queue.read_text().splitlines()), 28)

    def test_rollover_and_cli_isolation(self):
        self.queue.write_text(HEADER + "| Z | Zelkova |\n")
        run = self.command()
        self.assertEqual((run.returncode, run.stdout, run.stderr), (0, "Zelkova\n", ""))
        self.assertEqual(self.history.read_text(), "Alder\nZelkova\n")
        self.assertEqual(self.queue.read_text(), HEADER + "".join(f"| {s[0]} | {s} |\n" for s in BATCH))
        args, prompt, cwd = json.loads(self.call.read_text())
        for flag in ("--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
                     "--output-schema", "read-only", 'forced_login_method="chatgpt"',
                     'model_provider="openai"', "gpt-6.3-astra", 'model_reasoning_effort="low"'):
            self.assertIn(flag, args)
        self.assertNotIn("model_context_window", str(args))
        self.assertNotIn("alder", prompt.lower())
        self.assertNotIn("zelkova", prompt.lower())
        self.assertFalse(Path(cwd).exists())

    def test_failed_refill_retains_z_and_next_run_retries(self):
        self.queue.write_text(HEADER + "| Z | Zebra |\n")
        self.answer.write_text("fail")
        run = self.command()
        self.assertEqual((run.returncode, run.stdout), (0, "Zebra\n"))
        self.assertIn("Refill failed", run.stderr)
        self.assertNotIn("private transcript", run.stderr)
        self.assertEqual(self.history.read_text(), "Alder\nZebra\n")
        self.assertEqual(self.queue.read_text(), HEADER)
        self.answer.write_text(json.dumps({"names": BATCH}))
        retry = self.command()
        self.assertEqual(retry.stdout, "Aleaf\n")
        self.assertEqual(self.history.read_text(), "Alder\nZebra\nAleaf\n")
        self.assertTrue(self.queue.read_text().startswith(HEADER + "| B | Bleaf |\n"))

    def test_refuses_other_logins_and_api_keys(self):
        for status in ("Logged in using an API key", "Not logged in"):
            self.status.write_text(status)
            run = self.command()
            self.assertIn("ChatGPT sign-in required", run.stderr)
            self.assertEqual(run.stdout, "")
            self.assertFalse(self.call.exists())
            self.assertFalse(self.queue.exists())

    def test_invalid_or_reused_output_does_not_create_queue(self):
        for answer in ("oops", "{}", '{"names":[]}', *(
                json.dumps({"names": [bad] + BATCH[1:]})
                for bad in ("BleAf", "A way", "Alongggggg", "ALDER", 42))):
            with self.subTest(answer=answer):
                self.answer.write_text(answer)
                run = self.command()
                self.assertNotEqual(run.returncode, 0)
                self.assertEqual(run.stdout, "")
                self.assertFalse(self.queue.exists())
                self.assertEqual(self.history.read_text(), "Alder\n")

    def test_repair_only_colliding_initials_including_just_issued_z(self):
        self.queue.write_text(HEADER + "| Z | Zleaf |\n")
        client = Mock()
        client.ask.side_effect = [Mock(response={"names": BATCH}), Mock(response={"names": ["Zebra"]})]
        with redirect_stdout(StringIO()) as out:
            nextrel.issue(self.queue, self.history, client)
        self.assertEqual(out.getvalue(), "Zleaf\n")
        self.assertTrue(self.queue.read_text().endswith("| Z | Zebra |\n"))
        repair = client.ask.call_args.args[0]
        self.assertIn("zleaf", repair)
        self.assertNotIn("alder", repair)

    def test_overrides_and_timeout(self):
        self.answer.write_text("reply")
        client = Codex()
        with patch.dict(os.environ, self.env):
            result = client.ask("hello", model="other", effort="high",
                                verbosity="medium", context_window=32000)
            self.assertEqual(result.response, "reply")
            m = result.metrics
            self.assertEqual((m.model, m.effort, m.verbosity, m.context_window),
                             ("other", "high", "medium", 32000))
            self.assertIsNone(m.json_decoded)
            self.assertFalse(self.log.exists())
            args, prompt, _ = json.loads(self.call.read_text())
            self.assertEqual(prompt, "hello")
            for value in ("other", 'model_reasoning_effort="high"', 'model_verbosity="medium"',
                          "model_context_window=32000"):
                self.assertIn(value, args)
            self.assertIsNone(client.context_window)
            self.answer.write_text("wait")
            with self.assertRaisesRegex(CodexError, "timed out") as error:
                client.ask("hello", timeout=1, log_path=self.log)
            m = error.exception.metrics
            self.assertTrue(m.timed_out)
            self.assertIsNone(m.exit_code)
            self.assertEqual(m.total_tokens, 120)
            self.assertEqual(json.loads(self.log.read_text())["error_type"], "timeout")

    def ask(self, **overrides):
        with patch.dict(os.environ, self.env):
            return Codex().ask("private prompt 🌊", **overrides)

    def test_structured_metrics_and_repeat_events(self):
        answer = '{"text":"Montréal"}'
        self.answer.write_text(answer + "\n")
        with self.events.open("a") as stream:
            stream.write("\n" + json.dumps({"type": "turn.completed", "usage": self.usage}))
        result = self.ask(schema={"type": "object"}, log_path=self.log)
        self.assertEqual(result.response, {"text": "Montréal"})
        m = result.metrics
        self.assertTrue(m.success and m.structured and m.json_decoded and m.usage_complete)
        self.assertEqual((m.auth_exit_code, m.exit_code, m.error_type), (0, 0, None))
        self.assertEqual(datetime.fromisoformat(m.timestamp_utc).utcoffset(), timedelta(0))
        self.assertEqual(m.thread_id, "019b2b65-90b9-7146-aa08-800000000001")
        self.assertEqual((m.prompt_chars, m.prompt_bytes), (16, 19))
        self.assertEqual((m.response_chars, m.response_bytes), (len(answer), len(answer) + 1))
        self.assertEqual((m.total_tokens, m.uncached_input_tokens, m.cache_write_input_tokens),
                         (120, 40, 8))
        self.assertEqual((m.cache_hit_percent, m.reasoning_percent, m.reasoning_output_tokens),
                         (60, 25, 5))
        self.assertGreater(m.auth_duration_ms, 0)
        self.assertGreater(m.exec_duration_ms, 0)
        self.assertGreaterEqual(m.duration_ms, m.auth_duration_ms + m.exec_duration_ms)
        self.assertAlmostEqual(m.output_tokens_per_second, 20000 / m.exec_duration_ms)
        record = self.log.read_text()
        self.assertEqual(json.loads(record), vars(m))
        for private in ("private", "dummy", "Montr", "agent_message", "turn.completed"):
            self.assertNotIn(private, record)

    def test_unknown_partial_invalid_and_zero_usage(self):
        self.answer.write_text("ok")
        self.events.write_text("bad-json\nnull\n")
        m = self.ask().metrics
        self.assertEqual(m.malformed_events, 2)
        self.assertIsNone(m.total_tokens)
        self.assertIsNone(m.output_tokens_per_second)
        self.assertFalse(m.usage_complete)
        for usage, expected_total in [
                ({"input_tokens": 14, "output_tokens": False}, None),
                ({"input_tokens": 14, "output_tokens": -2}, None),
                ({"input_tokens": 14, "output_tokens": 2, "cached_input_tokens": 15,
                  "reasoning_output_tokens": 3}, 16)]:
            self.events.write_text(json.dumps({"type": "turn.completed", "usage": usage}))
            m = self.ask().metrics
            self.assertEqual(m.input_tokens, 14)
            self.assertEqual(m.total_tokens, expected_total)
            self.assertFalse(m.usage_complete)
            self.assertIsNone(m.cache_hit_percent)
            self.assertIsNone(m.reasoning_percent)
        zero = dict.fromkeys(self.usage, 0)
        self.events.write_text(json.dumps({"type": "turn.completed", "usage": zero}))
        m = self.ask().metrics
        self.assertTrue(m.usage_complete)
        self.assertEqual((m.total_tokens, m.uncached_input_tokens, m.output_tokens_per_second),
                         (0, 0, 0))
        self.assertIsNone(m.cache_hit_percent)
        self.assertIsNone(m.reasoning_percent)

    def test_failures_preserve_usage_and_log_only_metadata(self):
        events = self.events.read_text()
        for answer, event, kind in [
                ("private reply", "turn.failed", "turn_failed"),
                ("private reply", "error", "turn_failed"),
                ("fail", None, "exit"),
                ("no-file", None, "missing_response"),
                ("private invalid JSON", None, "invalid_json")]:
            with self.subTest(kind=kind):
                self.answer.write_text(answer)
                suffix = json.dumps({"type": event, "error": "private failure"}) if event else ""
                self.events.write_text(events + "\n" + suffix)
                with self.assertRaises(CodexError) as error:
                    self.ask(schema={"type": "object"}, log_path=self.log)
                m = error.exception.metrics
                self.assertEqual(m.error_type, kind)
                self.assertFalse(m.success)
                self.assertEqual(m.total_tokens, 120)
                self.assertEqual(m.exit_code, 7 if kind == "exit" else 0)
                self.assertIs(m.json_decoded, False if kind == "invalid_json" else None)
                self.assertNotIn("private", str(error.exception))
        self.status.write_text("Logged in using an API key")
        with self.assertRaises(CodexError) as error:
            self.ask(log_path=self.log)
        m = error.exception.metrics
        self.assertEqual(m.error_type, "auth")
        self.assertIsNone(m.exec_duration_ms)
        self.assertIsNone(m.total_tokens)
        records = self.log.read_text()
        self.assertNotIn("private", records)
        self.assertEqual(len(records.splitlines()), 6)
        self.assertTrue(all(not json.loads(line)["success"] for line in records.splitlines()))

    def test_unwritable_log_never_retries_or_masks_result(self):
        self.answer.write_text("ok")
        result = self.ask(log_path=self.home)
        self.assertEqual(result.response, "ok")
        self.assertTrue(result.metrics.log_failed)
        self.answer.write_text("fail")
        with self.assertRaises(CodexError) as error:
            self.ask(log_path=self.home)
        self.assertTrue(error.exception.metrics.log_failed)
        self.assertEqual(error.exception.metrics.error_type, "exit")
        self.assertEqual((self.home / "calls").read_text().splitlines(), ["exec", "exec"])


if __name__ == "__main__":
    unittest.main()
