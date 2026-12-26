"""Run with python3 -B -m unittest -v in this directory. Never calls real Codex."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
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
from codex_call import Codex, CodexError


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
assert args[0] == "exec" and args[-1] == "-"
assert Path.cwd() != home and not (Path.cwd() / "release-codenames.txt").exists()
(home / "call").write_text(json.dumps([args, sys.stdin.read(), str(Path.cwd())]))
answer = (home / "answer").read_text()
if answer == "wait":
    time.sleep(4)
if answer == "fail":
    print("private transcript", file=sys.stderr)
    sys.exit(7)
if "--output-schema" in args:
    json.loads(Path(args[args.index("--output-schema")+1]).read_text())
print("noise")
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

    def command(self):
        return subprocess.run([str(self.home / "nextrel.py")], cwd=self.home, env=self.env,
                              text=True, capture_output=True, timeout=10)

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
        client.ask.side_effect = [{"names": BATCH}, {"names": ["Zebra"]}]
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
            self.assertEqual(client.ask("hello", model="other", effort="high",
                                        verbosity="medium", context_window=32000), "reply")
            args, prompt, _ = json.loads(self.call.read_text())
            self.assertEqual(prompt, "hello")
            for value in ("other", 'model_reasoning_effort="high"', 'model_verbosity="medium"',
                          "model_context_window=32000"):
                self.assertIn(value, args)
            self.assertIsNone(client.context_window)
            self.answer.write_text("wait")
            with self.assertRaisesRegex(CodexError, "timed out"):
                client.ask("hello", timeout=1)


if __name__ == "__main__":
    unittest.main()
