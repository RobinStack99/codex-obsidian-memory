"""Optional isolated CLI tests. Use only disposable, synthetic notes."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(__file__).resolve().with_name("codex_memory.py")


class MemoryCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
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
