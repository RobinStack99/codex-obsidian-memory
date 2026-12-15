"""Optional isolated CLI tests. Use only disposable, synthetic notes."""

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(__file__).resolve().with_name("codex_memory.py")


class MemoryCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.configure_home(Path(tmp.name).resolve())

    def configure_home(self, home):
        self.home = home
        self.home.mkdir(exist_ok=True)
        self.codex = self.home / ".codex"
        self.codex.mkdir()
        self.hooks = self.codex / "hooks.json"
        self.bin = self.home / ".local/bin/codex-memory"
        self.project = self.home / "example project"
        self.project.mkdir()
        self.vault = self.home / "note vault"
        self.other = {"hooks": [{"type": "command", "command": "echo existing"}]}
        self.original = {"description": "keep", "hooks": {"Stop": [self.other]}}
        self.hooks.write_text(json.dumps(self.original))
        self.env = {"HOME": str(self.home), "CODEX_HOME": str(self.codex),
                    "PATH": os.environ["PATH"], "GIT_CEILING_DIRECTORIES": str(self.home)}

    def cli(self, *args, text="", expected=0, source=False, cwd=None):
        command = [sys.executable, "-I", str(SOURCE if source else self.bin), *args]
        result = subprocess.run(command, cwd=cwd or self.project, env=self.env,
                                text=True, input=text, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, expected, result.stderr)
        return result.stdout

    def install(self):
        self.cli("install", "--vault", str(self.vault), source=True)

    def hook(self, name, cwd=None, **fields):
        event = dict(hook_event_name=name, cwd=str(cwd or self.project), **fields)
        return json.loads(self.cli("hook", name, text=json.dumps(event)))

    def test_reinstall_and_remove(self):
        self.install()
        self.install()
        self.cli("doctor")
        data = json.loads(self.hooks.read_text())
        self.assertEqual(len(data["hooks"]["Stop"]), 2)
        self.assertIn(self.other, data["hooks"]["Stop"])
        note = Path(self.cli("save", text="Goal: Check paging").strip())
        self.cli("uninstall")
        self.assertTrue(note.is_file())
        self.assertFalse(self.bin.exists())
        self.assertEqual(json.loads(self.hooks.read_text())["hooks"]["Stop"], [self.other])

    def test_quoted_home_lifecycle(self):
        self.configure_home(self.home / "Robin's notes 示例")
        self.install()
        self.cli("doctor")
        manual = Path(self.cli("save", text="Goal: Check paging").strip())
        self.assertIn("Check paging", self.cli("load"))

        # Invoke the exact shell command registered with Codex. A successful
        # hook exit alone does not prove the checkpoint reached the vault.
        groups = json.loads(self.hooks.read_text())["hooks"]["Stop"]
        command = groups[-1]["hooks"][0]["command"]
        payload = {"hook_event_name": "Stop", "cwd": str(self.project),
                   "last_assistant_message": "Status: Saved from the registered hook"}
        proc = subprocess.run(["/bin/sh", "-c", command], cwd=self.project, env=self.env,
                              text=True, input=json.dumps(payload), capture_output=True, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {})
        self.assertEqual(len(list(manual.parent.glob("*.md"))), 2)
        self.install()
        self.cli("doctor")
        context = self.hook("SessionStart")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Saved from the registered hook", context)
        self.cli("uninstall")
        self.assertTrue(manual.exists())
        self.assertFalse(self.bin.exists())
        self.assertEqual(json.loads(self.hooks.read_text())["hooks"]["Stop"], [self.other])

    def test_invalid_bindings_cannot_claim_hooks(self):
        self.install()
        path = self.codex / "codex-obsidian-memory/settings.json"
        settings = json.loads(path.read_text())
        before = self.hooks.read_bytes()
        valid = settings["commands"]["Stop"]
        for invalid in (valid + " extra", valid + "'", None,
                        settings["commands"]["SessionStart"],
                        shlex.join([sys.executable, "-I", str(self.bin) + "-other", "hook", "Stop"])):
            with self.subTest(command=invalid):
                settings["commands"]["Stop"] = invalid
                path.write_text(json.dumps(settings))
                self.cli("uninstall", expected=1)
                self.assertEqual(self.hooks.read_bytes(), before)
                self.assertTrue(self.bin.exists())

    def test_unmanaged_quoted_binding_blocks_install(self):
        self.configure_home(self.home / "user's folder")
        hook = shlex.join([sys.executable, "-I", str(self.bin), "hook", "Stop"])
        self.other["hooks"][0]["command"] = hook
        self.hooks.write_text(json.dumps(self.original))
        self.cli("install", "--vault", str(self.vault), source=True, expected=1)
        self.assertEqual(json.loads(self.hooks.read_text()), self.original)
        self.assertFalse(self.bin.exists())

    def test_project_consent_and_duplicate_window(self):
        self.install()
        other = self.home / "other"
        other.mkdir()
        for value in ["first", "first", "second"]:
            self.hook("Stop", last_assistant_message="状态：" + value)
        self.assertEqual(len(list(self.vault.glob("Codex Memory/projects/*/sessions/*.md"))), 2)
        self.assertEqual(self.hook("SessionStart", other), {})
        self.assertIn("second", self.hook("SessionStart")["hookSpecificOutput"]["additionalContext"])
        self.cli("disable")
        self.assertEqual(self.hook("SessionStart"), {})

    def test_transcript_selection_and_filtering(self):
        self.install()
        sessions = self.codex / "sessions"
        sessions.mkdir()
        path = sessions / "sample.jsonl"
        transcript = [{"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "Goal: private prompt"}]},
            {"type": "message", "role": "assistant", "content": [
                {"type": "output_text", "text": "Goal: inspect cursor\nStatus: password=sample"}]},
            {"type": "function_call_output", "output": "Next: raw tool output"}]
        path.write_text("\n".join(json.dumps({"payload": o}) for o in transcript))
        self.hook("PreCompact", transcript_path=str(path))
        text = self.cli("load")
        self.assertIn("inspect cursor", text)
        for fragment in ("private prompt", "password=sample", "raw tool output"):
            self.assertNotIn(fragment, text)

    def test_malformed_config_preserved(self):
        self.hooks.write_text("{")
        self.cli("install", source=True, expected=1)
        self.assertEqual(self.hooks.read_text(), "{")
        self.assertFalse(self.bin.exists())

    def test_no_linked_directories(self):
        self.install()
        (self.vault / "Codex Memory").symlink_to(self.project, target_is_directory=True)
        self.cli("save", text="Goal: stay local", expected=1)
        self.assertFalse((self.project / "projects").exists())


if __name__ == "__main__":
    unittest.main()
