"""Small, domain-independent interface to the signed-in Codex CLI."""
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


class CodexError(RuntimeError):
    pass


@dataclass(frozen=True)
class Codex:
    model: str = "gpt-6.3-astra"
    effort: str = "low"
    verbosity: str = "low"
    context_window: int | None = None
    timeout: float = 120
    executable: str = "codex"

    def ask(self, prompt: str, *, schema: dict | None = None, **overrides):
        """Return text, or decoded JSON when a response schema is supplied."""
        cfg = replace(self, **overrides)
        # Do not inherit API keys, endpoint overrides or a parent Codex session.
        env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
        with TemporaryDirectory(prefix="codex-call-") as directory:
            def run(args, stdin=""):
                try:
                    return subprocess.run(
                        [cfg.executable, *args], cwd=directory, env=env,
                        input=stdin, capture_output=True, encoding="utf-8",
                        timeout=cfg.timeout,
                    )
                except subprocess.TimeoutExpired as exc:
                    raise CodexError(f"Codex timed out after {cfg.timeout}s") from exc
                except OSError as exc:
                    raise CodexError(f"Cannot run Codex: {exc}") from exc

            status = run(["login", "status"])
            lines = (status.stdout + "\n" + status.stderr).splitlines()
            if status.returncode or "Logged in using ChatGPT" not in lines:
                raise CodexError("ChatGPT sign-in required. Check 'codex login status'.")

            output = Path(directory) / "answer"
            args = [
                "exec", "--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
                "--sandbox", "read-only", "--model", cfg.model,
                "--output-last-message", str(output), "--color", "never",
                "--disable", "shell_tool", "--disable", "apps", "--disable", "hooks",
                "--disable", "multi_agent",
            ]
            options = {
                "forced_login_method": "chatgpt",
                "model_provider": "openai",
                "approval_policy": "never",
                "web_search": "disabled",
                "project_doc_max_bytes": 0,
                "model_reasoning_effort": cfg.effort,
                "model_verbosity": cfg.verbosity,
                "model_context_window": cfg.context_window,
            }
            for key, value in options.items():
                if value is not None:
                    args.extend(["-c", f"{key}={json.dumps(value)}"])
            if schema is not None:
                path = Path(directory) / "schema.json"
                path.write_text(json.dumps(schema), encoding="utf-8")
                args.extend(["--output-schema", str(path)])
            result = run([*args, "-"], prompt)
            if result.returncode:
                # Never forward the transcript (it can include the entire prompt).
                raise CodexError(f"codex exec exited {result.returncode}. Check model, login and usage limits.")
            if not output.is_file():
                raise CodexError("Codex returned no final message")
            answer = output.read_text(encoding="utf-8").strip()
            if not answer:
                raise CodexError("Codex returned an empty message")
            if schema is None:
                return answer
            try:
                return json.loads(answer)
            except json.JSONDecodeError as exc:
                raise CodexError("Codex returned invalid JSON") from exc
