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
        self.bin = self.home / ".local/bin" / ("agent-memory.py" if os.name == "nt" else "agent-memory")
        self.project = self.home / "example project"
        self.project.mkdir()
        self.vault = self.home / "note vault"
        self.other = {"hooks": [{"type": "command", "command": "echo existing"}]}
        self.original = {"description": "keep", "hooks": {"Stop": [self.other]}}
        self.hooks.write_text(json.dumps(self.original))
        self.env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR", "ComSpec", "PATHEXT",
                                                "TEMP", "TMP", "LOCALAPPDATA") if k in os.environ}
        self.env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(self.codex),
                        CLAUDE_CONFIG_DIR=str(home / ".claude"), GIT_CEILING_DIRECTORIES=str(home))

    def cli(self, *args, text="", expected=0, source=False, cwd=None):
        command = [sys.executable, "-I", str(SOURCE if source else self.bin), *args]
        result = subprocess.run(command, cwd=cwd or self.project, env=self.env,
                                encoding="utf-8", input=text, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, expected, result.stderr)
        return result.stdout

    def install(self, clients="codex"):
        self.cli("install", "--clients", clients, "--vault", str(self.vault), source=True)

    def hook(self, name, cwd=None, **fields):
        event = dict(hook_event_name=name, cwd=str(cwd or self.project), **fields)
        return json.loads(self.cli("hook", name, text=json.dumps(event)))

    def test_reinstall_and_remove(self):
        self.install()
        self.install()
        self.cli("doctor")
        data = json.loads(self.hooks.read_text(encoding="utf-8"))
        self.assertEqual(len(data["hooks"]["Stop"]), 2)
        self.assertIn(self.other, data["hooks"]["Stop"])
        note = Path(self.cli("save", text="Goal: Check paging").strip())
        self.cli("uninstall")
        self.assertTrue(note.is_file())
        self.assertFalse(self.bin.exists())
        self.assertEqual(json.loads(self.hooks.read_text(encoding="utf-8"))["hooks"]["Stop"], [self.other])

    def test_quoted_home_lifecycle(self):
        self.configure_home(self.home / "Robin's notes 示例")
        self.install()
        self.cli("doctor")
        manual = Path(self.cli("save", text="Goal: Check paging").strip())
        self.assertIn("Check paging", self.cli("load"))

        # Invoke the exact shell command registered with Codex. A successful
        # hook exit alone does not prove the checkpoint reached the vault.
        self.registered("codex", "Stop", last_assistant_message="Status: Saved from the registered hook")
        self.assertEqual(len(list(manual.parent.glob("*.md"))), 2)
        self.install()
        self.cli("doctor")
        context = self.hook("SessionStart")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Saved from the registered hook", context)
        self.cli("uninstall")
        self.assertTrue(manual.exists())
        self.assertFalse(self.bin.exists())
        self.assertEqual(json.loads(self.hooks.read_text(encoding="utf-8"))["hooks"]["Stop"], [self.other])

    def test_modified_bindings_are_not_removed(self):
        self.install()
        data = json.loads(self.hooks.read_text(encoding="utf-8"))
        entry = data["hooks"]["Stop"][-1]["hooks"][0]
        entry["command"] += " extra"
        self.hooks.write_text(json.dumps(data))
        self.cli("uninstall", expected=1)
        self.assertEqual(json.loads(self.hooks.read_text(encoding="utf-8")), data)
        self.assertTrue(self.bin.exists())

    def test_unmanaged_quoted_binding_blocks_install(self):
        self.configure_home(self.home / "user's folder")
        hook = shlex.join([sys.executable, "-I", str(self.bin), "hook", "Stop"])
        self.other["hooks"][0]["command"] = hook
        self.hooks.write_text(json.dumps(self.original))
        self.cli("install", "--clients", "codex", "--vault", str(self.vault), source=True, expected=1)
        self.assertEqual(json.loads(self.hooks.read_text(encoding="utf-8")), self.original)
        self.assertFalse(self.bin.exists())

    def test_project_consent_and_duplicate_window(self):
        self.install()
        other = self.home / "other"
        other.mkdir()
        for value in ["first", "first", "second"]:
            self.hook("Stop", last_assistant_message="状态：" + value)
        self.assertEqual(len(list(self.vault.glob("Agent Memory/projects/*/sessions/*.md"))), 2)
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
        self.cli("install", "--clients", "codex", source=True, expected=1)
        self.assertEqual(self.hooks.read_text(encoding="utf-8"), "{")
        self.assertFalse(self.bin.exists())

    def test_no_linked_directories(self):
        self.install()
        try:
            (self.vault / "Agent Memory").symlink_to(self.project, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J",
                            str(self.vault / "Agent Memory"), str(self.project)], check=True)
        self.cli("save", text="Goal: stay local", expected=1)
        self.assertFalse((self.project / "projects").exists())



    def registered(self, client, name, cwd=None, **fields):
        path = {"codex": self.hooks, "claude": self.home / ".claude/settings.json",
                "gemini": self.home / ".gemini/settings.json"}[client]
        binding = json.loads(path.read_text(encoding="utf-8"))["hooks"][name][-1]["hooks"][0]
        if client == "claude":
            argv = [binding["command"], *binding["args"]]
        elif os.name == "nt":
            argv = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", binding["command"]]
        else:
            argv = ["/bin/sh", "-c", binding["command"]]
        payload = {"hook_event_name": name, "cwd": str(cwd or self.project), **fields}
        proc = subprocess.run(argv, cwd=self.project, env=self.env, encoding="utf-8",
                              input=json.dumps(payload, ensure_ascii=False), capture_output=True, timeout=25)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("ERROR", proc.stderr)
        if client == "claude" and name == "PreCompact":
            self.assertEqual(proc.stdout, "")
            return {}
        return json.loads(proc.stdout)

    def test_cross_client_roundtrip(self):
        self.configure_home(self.home / "Demo's 跨平台")
        self.install("codex,claude,gemini")
        self.registered("codex", "Stop", last_assistant_message="Goal: 跨客户端分页")
        self.assertIn("跨客户端分页", self.registered("claude", "SessionStart")["hookSpecificOutput"]["additionalContext"])
        self.registered("claude", "Stop", last_assistant_message="Status: found page two")
        self.assertIn("found page two", self.registered("gemini", "SessionStart")["hookSpecificOutput"]["additionalContext"])
        self.registered("gemini", "AfterAgent", prompt_response="Next: 核对游标", prompt="Goal: OMIT")
        result = self.registered("codex", "SessionStart")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("核对游标", result)
        self.assertNotIn("OMIT", result)
        self.assertIn("跨客户端分页", result)
        self.cli("doctor")
        self.cli("uninstall")

    def test_claude_compaction(self):
        self.install("claude")
        location = self.home / ".claude/projects/demo/notes.jsonl"
        location.parent.mkdir(parents=True)
        msg = {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "Goal: OMIT"},
            {"type": "text", "text": "Goal: test sample"},
            {"type": "tool_use", "input": {"text": "Status: OMIT"}},
            {"type": "text", "text": "Next: 第二行"}]}}
        location.write_text(json.dumps(msg), encoding="utf-8")
        self.registered("claude", "PreCompact", transcript_path=str(location))
        self.registered("claude", "Stop", last_assistant_message="Goal: test sample\nNext: 第二行")
        result = self.cli("load")
        self.assertIn("test sample", result)
        self.assertIn("第二行", result)
        self.assertNotIn("OMIT", result)
        self.assertEqual(len(list(self.vault.glob("Agent Memory/projects/*/sessions/*.md"))), 1)
        self.assertEqual(json.loads(self.hooks.read_text(encoding="utf-8")), self.original)

    def test_cross_client_scope(self):
        self.install()
        other = self.home / "other"
        other.mkdir()
        self.cli("enable", cwd=other)
        self.cli("save", text="Goal: restricted example", cwd=other)
        self.install("codex,claude")
        self.assertEqual(self.registered("claude", "SessionStart", cwd=other), {})
        self.assertIn("restricted example", self.registered("codex", "SessionStart", cwd=other)["hookSpecificOutput"]["additionalContext"])
        self.cli("enable", "--clients", "claude", cwd=other)
        self.assertEqual(self.registered("codex", "SessionStart", cwd=other), {})
        self.assertIn("restricted example", self.registered("claude", "SessionStart", cwd=other)["hookSpecificOutput"]["additionalContext"])
        self.cli("disable", cwd=other)
        self.assertEqual(self.registered("claude", "SessionStart", cwd=other), {})

    def test_manual_json_no_config(self):
        self.install("manual")
        self.assertFalse((self.home / ".claude").exists())
        self.assertFalse((self.home / ".gemini").exists())
        self.assertEqual(json.loads(self.hooks.read_text(encoding="utf-8")), self.original)
        reply = self.cli("save", "--json", text=json.dumps({"Goal": "继续", "Next": "Read notes"}))
        self.assertTrue(json.loads(reply)["saved"])
        result = json.loads(self.cli("load", "--json"))["context"]
        self.assertIn("继续", result)
        self.cli("save", "--json", text='{"unrecognized":1}', expected=1)
        self.cli("uninstall")

    def test_windows_utf8_pipeline(self):
        self.install("manual")
        text = '\ufeff{"Goal":"跨客户端交接"}\r\n'
        self.assertTrue(json.loads(self.cli("save", "--json", text=text))["saved"])
        self.cli("save", text="\ufeffNext: 检查游标\r\n")
        restored = json.loads(self.cli("load", "--json"))["context"]
        self.assertIn("跨客户端交接", restored)
        self.assertIn("检查游标", restored)
        self.cli("save", "--json", text='\ufeff{"Goal":', expected=1)

    def test_multi_client_conflict_is_atomic(self):
        bad = self.home / ".gemini/settings.json"
        bad.parent.mkdir()
        bad.write_text('{"duplicate":1,"duplicate":2}')
        self.cli("install", "--clients", "codex,claude,gemini", source=True, expected=1)
        self.assertFalse(self.bin.exists())
        self.assertFalse((self.home / ".claude/settings.json").exists())
        self.assertEqual(json.loads(self.hooks.read_text(encoding="utf-8")), self.original)

    def test_reconfigure_and_preserve_other_settings(self):
        settings = self.home / ".claude/settings.json"
        settings.parent.mkdir()
        other = {"model": "example", "hooks": {"Stop": [self.other]}}
        settings.write_text(json.dumps(other))
        self.install("claude,gemini")
        self.install("claude,gemini")
        self.cli("doctor")
        self.install("gemini")
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), other)
        self.cli("uninstall")
        self.assertEqual(json.loads((self.home / ".gemini/settings.json").read_text(encoding="utf-8")), {})
        self.assertTrue(list((self.home / ".agent-memory/backups").glob("*/claude.json")))

    def test_windows_commands(self):
        import runpy
        mod = runpy.run_path(str(SOURCE))
        argv = [r"C:\Program Files\Python\python.exe", "-I", r"C:\Users\O'Brien\示例.py", "hook"]
        self.assertEqual(mod["shell_command"](argv, "powershell"),
                         r"& 'C:\Program Files\Python\python.exe' '-I' 'C:\Users\O''Brien\示例.py' 'hook'")
        self.assertEqual(mod["shell_command"](argv, "cmd"),
                         '''"C:\\Program Files\\Python\\python.exe" "-I" "C:\\Users\\O'Brien\\示例.py" "hook"''')
        self.assertEqual(mod["summarize"]("Status: C:\\Users\\Example\\hidden", False), {})
        with self.assertRaises(mod["MemoryErrorCLI"]):
            mod["shell_command"](["%temp%"], "cmd")

    def test_windows_edited_notes_and_config(self):
        self.hooks.write_bytes(b"\xef\xbb\xbf" + json.dumps(self.original).encode() + b"\r\n")
        original = self.hooks.read_bytes()
        self.install("claude,codex")
        backup = next((self.home / ".agent-memory/backups").glob("*/codex.json"))
        self.assertEqual(backup.read_bytes(), original)
        current = Path(self.cli("save", text="Goal: first").strip()).parents[1] / "current.md"
        current.write_bytes(b"\xef\xbb\xbf" + current.read_bytes().replace(b"\n", b"\r\n"))
        self.cli("save", text="Goal: second")
        self.assertEqual(current.read_text(encoding="utf-8").count("## Goal"), 1)
        self.cli("enable", "--clients", "codex")
        self.cli("install", source=True)
        self.assertEqual(self.registered("claude", "SessionStart"), {})
        self.assertIn("second", self.registered("codex", "SessionStart")["hookSpecificOutput"]["additionalContext"])

    def test_modified_handler_options_are_preserved(self):
        self.install("codex,claude,gemini")
        path = self.home / ".claude/settings.json"
        config = json.loads(path.read_text(encoding="utf-8"))
        config["hooks"]["Stop"][0]["hooks"][0]["timeout"] = 42
        path.write_text(json.dumps(config), encoding="utf-8")
        originals = {p: p.read_bytes() for p in (self.hooks, self.bin, path, self.home / ".gemini/settings.json")}
        self.assertIn("CHECK  claude Stop", self.cli("doctor", expected=1))
        self.cli("install", source=True, expected=1)
        self.cli("uninstall", expected=1)
        for p, content in originals.items():
            self.assertEqual(p.read_bytes(), content)

    def test_noop_reinstall_preserves_client_file_bytes(self):
        self.install()
        config = json.loads(self.hooks.read_text(encoding="utf-8"))
        original = b"\xef\xbb\xbf" + json.dumps(config).encode() + b"\r\n"
        self.hooks.write_bytes(original)
        self.cli("install", source=True)
        self.assertEqual(self.hooks.read_bytes(), original)
        self.cli("doctor")
        self.cli("uninstall")

    def test_v020_upgrade(self):
        """Use the exact Git blob of the published preview, without a network request."""
        import hashlib
        if not (SOURCE.parent / ".git").exists():
            self.skipTest("Requires repository history including v0.2.0")
        preview = subprocess.run(
            ["git", "show", "ee297875d9c4f73dbbf62f8793c7a769fce5f604:codex_memory.py"],
            cwd=SOURCE.parent, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
        if preview.returncode:
            self.skipTest("Fetch the v0.2.0 history for the upgrade check")
        self.assertEqual(hashlib.sha256(preview.stdout).hexdigest(),
                         "17ff461395940506faab9958ddcb3dcf039089a94b095ce734adfc1ef46acea3")
        old = self.home / "preview.py"
        old.write_bytes(preview.stdout)
        subprocess.run([sys.executable, "-I", str(old), "install", "--clients", "codex,claude,gemini",
                        "--vault", str(self.vault)], env=self.env, cwd=self.project, capture_output=True,
                       check=True, timeout=30)
        self.cli("enable", "--clients", "codex,claude")
        note = Path(self.cli("save", text="Goal: 预览版交接").strip())
        original = note.read_bytes()
        self.cli("install", source=True)
        self.assertEqual(self.cli("--version").strip(), "0.2.1")
        self.cli("doctor")
        self.assertEqual(self.registered("gemini", "SessionStart"), {})
        self.assertIn("预览版交接", self.registered("claude", "SessionStart")["hookSpecificOutput"]["additionalContext"])
        self.cli("uninstall")
        self.assertEqual(note.read_bytes(), original)
        self.assertEqual(json.loads(self.hooks.read_text(encoding="utf-8")), self.original)

    def test_host_shell_selection(self):
        self.configure_home(self.home / "A's home 中文")
        self.cli("install", "--clients", "codex", "--codex-shell", "cmd", "--vault", str(self.vault), source=True)
        if os.name == "nt":
            binding = json.loads(self.hooks.read_text(encoding="utf-8"))["hooks"]["Stop"][-1]["hooks"][0]
            event = {"hook_event_name": "Stop", "cwd": str(self.project), "last_assistant_message": "Next: 中文交接"}
            proc = subprocess.run('cmd.exe /d /s /c "' + binding["command"] + '"', env=self.env,
                                  cwd=self.project, capture_output=True, timeout=25, encoding="utf-8",
                                  input=json.dumps(event))
            self.assertEqual(proc.returncode, 0, proc.stderr)
        else:
            self.registered("codex", "Stop", last_assistant_message="Next: 中文交接")
        self.assertIn("中文交接", self.cli("load"))
        self.cli("install", "--codex-shell", "powershell", source=True)
        self.assertIn("中文交接", self.registered("codex", "SessionStart")["hookSpecificOutput"]["additionalContext"])
        self.cli("uninstall")


    def test_concurrent_clients(self):
        import concurrent.futures
        self.install("codex,claude,gemini")
        def send(i):
            return self.cli("save", text=f"Goal: handoff number {i}")
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            paths = list(pool.map(send, range(8)))
        self.assertEqual(len(set(paths)), 8)
        self.assertTrue(all(Path(name.strip()).exists() for name in paths))
        index = Path(paths[0].strip()).parents[1] / "current.md"
        self.assertEqual(index.read_text(encoding="utf-8").count("](sessions/"), 8)

    def test_upgrade_legacy_layout(self):
        import hashlib
        old = self.home / ".local/bin/codex-memory"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"legacy fixture\n")
        cfg = self.codex / "codex-obsidian-memory/settings.json"
        cfg.parent.mkdir()
        self.vault.mkdir()
        original = json.loads(self.hooks.read_text(encoding="utf-8"))
        commands = {}
        for event in ("SessionStart", "Stop", "PreCompact"):
            commands[event] = shlex.join([sys.executable, "-I", str(old), "hook", event])
            original["hooks"].setdefault(event, []).append(
                {"hooks": [{"type": "command", "command": commands[event]}]})
        self.hooks.write_text(json.dumps(original))
        cfg.write_text(json.dumps({"tool": "codex-obsidian-memory", "version": "0.1.1",
                                  "projects": [], "commands": commands, "vault": str(self.vault),
                                  "digest": hashlib.sha256(old.read_bytes()).hexdigest()}))
        self.install("codex,claude")
        self.assertFalse(cfg.exists())
        self.cli("doctor")
        self.assertEqual(old.read_bytes(), self.bin.read_bytes())
        saved = Path(self.cli("save", text="Goal: upgrade").strip())
        self.assertIn("Codex Memory", saved.parts)
        self.cli("uninstall")
        self.assertTrue(saved.exists())
        self.assertFalse(old.exists())


if __name__ == "__main__":
    unittest.main()
