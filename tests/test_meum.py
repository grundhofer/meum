"""python3 -m unittest discover tests: calls meum.py the way Claude Code does, with a HOME of its own."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

MEUM = Path(__file__).resolve().parent.parent / "scripts" / "meum.py"
ME, OTHER = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


class Meum(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.projects = self.home / "Projects"
        self.log = self.home / ".local" / "state" / "meum" / "log.jsonl"
        self.calls = 0
        self.app = self.repo("apps/shop")
        self.file = self.app / "a.txt"

    def repo(self, name):
        d = self.projects / name
        d.mkdir(parents=True)
        (d / "a.txt").write_text("old")
        for c in (["init", "-q"], ["add", "a.txt"],
                  ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", str(d), *c], check=True)
        return d

    def meum(self, *args, stdin=None, sid=ME):
        env = {"HOME": str(self.home), "PATH": os.environ["PATH"], "CLAUDE_CODE_SESSION_ID": sid}
        r = subprocess.run([sys.executable, str(MEUM), *args], input=stdin, env=env, cwd=self.home,
                           capture_output=True, text=True)
        self.assertEqual(r.stderr, "")
        return r.stdout

    def hook(self, tool, inp, sid=ME, call=None):
        self.calls += 1
        out = self.meum("hook", sid=sid, stdin=json.dumps(
            {"tool_name": tool, "tool_input": inp, "session_id": sid, "tool_use_id": call or f"call{self.calls}",
             "cwd": str(self.app)}))
        return json.loads(out)["hookSpecificOutput"] if out else None

    def edit(self, sid=ME):
        """A session edits the file: first the hook runs, then the new version is written."""
        out = self.hook("Edit", {"file_path": str(self.file)}, sid)
        self.file.write_text(f"version {self.calls}")
        return out

    def bash(self, command, **kw):
        return self.hook("Bash", {"command": command}, **kw)

    def shell(self, command, change=None, sid=ME, ms=0, event="PostToolUse", **response):
        """A session's shell command changes something; then the hook runs."""
        if change:
            change()
        self.meum("hook", sid=sid, stdin=json.dumps(
            {"hook_event_name": event, "tool_name": "Bash", "tool_input": {"command": command}, "session_id": sid,
             "duration_ms": ms, "cwd": str(self.app), "tool_response": response}))

    def write(self):
        self.file.write_text("by a shell command")

    # --- edits
    def test_my_own_change_is_silent(self):
        self.edit()
        self.assertIsNone(self.edit())

    def test_change_of_another_session_warns_once(self):
        self.edit(OTHER)
        call = {"file_path": str(self.file)}
        self.assertIn("session 22222222", self.hook("Edit", call)["additionalContext"])
        self.assertIsNone(self.hook("Edit", call))

    def test_change_of_unknown_origin_warns(self):
        self.file.write_text("new")
        self.assertIn("unknown origin", self.edit()["additionalContext"])

    def test_file_changed_by_my_shell_command_is_mine(self):
        for command in (f"sed -i x {self.file}", "sed -i x a.txt", f"cd {self.app.parent} && sed -i x shop/a.txt",
                        f"cd {self.app.parent}; cd shop && echo x >a.txt"):
            with self.subTest(command):
                self.log.unlink(missing_ok=True)
                self.shell(command, self.write)
                self.assertIsNone(self.bash("git add -A"))

    def test_failed_shell_command_counts_too(self):
        self.shell("sed -i x a.txt; false", self.write, event="PostToolUseFailure")
        self.assertIsNone(self.edit())

    def test_files_listed_by_claude_code_are_mine(self):
        self.shell("make format", self.write, bashEditDiff={"changedFiles": [str(self.file)]})
        self.assertIsNone(self.edit())

    def test_reading_a_foreign_file_does_not_make_it_mine(self):
        self.write()
        past = time.time() - 60
        os.utime(self.file, (past, past))
        self.shell("cat a.txt", ms=2000)
        self.assertIn("unknown origin", self.edit()["additionalContext"])

    def test_shell_command_does_not_take_over_a_parallel_edit(self):
        self.edit(OTHER)
        self.shell("make format", ms=5000, bashEditDiff={"changedFiles": [str(self.file)]})
        self.assertIn("22222222", self.edit()["additionalContext"])

    # --- risky git commands
    def test_stops_once_then_lets_the_same_command_pass(self):
        self.edit(OTHER)
        command = f"git -C {self.app} add -A"
        self.assertEqual(self.bash(command)["permissionDecision"], "deny")
        self.assertIsNone(self.bash(command))
        self.assertEqual(self.bash(command)["permissionDecision"], "deny")

    def test_every_risky_command_is_stopped(self):
        self.file.write_text("new")
        for command in ("git add .", "git add --all", "git stash", "git stash push -u", "git reset --hard",
                        "git checkout -- a.txt", "git checkout .", "git restore a.txt", f"cd {self.app}; git add -A",
                        "git checkout HEAD -- a.txt", "git checkout HEAD .", "git restore -s HEAD .",
                        "git stash push -m 'some text'", "git stash save text", "git stash push a.txt"):
            with self.subTest(command):
                self.assertEqual(self.bash(command)["permissionDecision"], "deny")
        (self.app / "b.txt").write_text("untracked")
        for command in ("git clean -fd", "git clean -d -f", "git clean --force"):
            with self.subTest(command):
                self.assertEqual(self.bash(command)["permissionDecision"], "deny")

    def test_harmless_commands_pass(self):
        self.file.write_text("new")
        for command in ("git status", "git add a.txt", "git stash list", "git stash pop", "git restore --staged a.txt",
                        "git restore b.txt", "git clean -fd", "git clean -n", "git checkout main",
                        "git checkout -b new", "git checkout HEAD -- b.txt", "git stash push b.txt", "echo git"):
            with self.subTest(command):
                self.assertIsNone(self.bash(command))

    def test_my_own_changes_pass(self):
        self.edit()
        self.assertIsNone(self.bash(f"cd {self.app} && git add ."))

    def test_refused_edit_does_not_make_the_file_mine(self):
        self.edit(OTHER)
        past = time.time() - 60
        os.utime(self.file, (past, past))
        entry = json.loads(self.log.read_text())
        self.log.write_text(json.dumps({**entry, "ts": past}) + "\n")
        self.hook("Edit", {"file_path": str(self.file)})       # nobody writes afterwards
        self.assertIn("22222222", self.bash("git add -A")["permissionDecisionReason"])

    def test_two_hooks_check_a_call_only_once(self):
        self.file.write_text("new")
        self.assertEqual(self.bash("git add -A", call="x1")["permissionDecision"], "deny")
        self.assertIsNone(self.bash("git add -A", call="x1"))
        self.assertIsNone(self.bash("git add -A", call="x2"))   # sent again: both let it pass
        self.assertIsNone(self.bash("git add -A", call="x2"))

    def test_hook_works_beside_a_folder_named_hook(self):
        (self.home / "hook").mkdir()
        self.file.write_text("new")
        self.assertIsNotNone(self.bash("git add -A"))

    def test_log_keeps_neither_commands_nor_content(self):
        self.file.write_text("new")
        self.bash("git add -A # zebra words")
        self.shell("echo zebra words", stdout="zebra")
        for f in self.log.parent.rglob("*.*"):
            self.assertNotIn("zebra", f.read_text())

    def test_long_log_is_trimmed(self):
        self.edit(OTHER)
        old = json.dumps({"ts": 1, "session": OTHER, "tool": "Edit", "file": "/x" + "y" * 1000}) + "\n"
        self.log.write_text(old * 5200 + self.log.read_text())
        self.edit()
        self.assertLess(self.log.stat().st_size, 2000)
        self.assertIn(str(self.file), self.log.read_text())

    # --- overview
    def test_all_finds_repositories_in_subfolders(self):
        self.file.write_text("new")
        self.repo("apps/clean")
        out = self.meum("all")
        self.assertIn("apps/shop", out)
        self.assertNotIn("apps/clean", out)

    def test_name_alone_finds_the_clone_before_its_worktree(self):
        tree = self.projects / "a-worktrees" / "shop"
        subprocess.run(["git", "-C", str(self.app), "worktree", "add", "-q", str(tree)], check=True)
        self.assertTrue(self.meum("shop").startswith(f"{self.app}  ["))

    def test_active_session_is_shown_only_for_its_repository(self):
        clean, idle = self.repo("apps/clean"), self.repo("apps/idle")
        self.shell(f"cd {clean} && ls", sid=OTHER)
        self.assertIn("22222222", self.meum("clean"))
        self.assertIn("FREE", self.meum("idle"))
        self.assertIn("apps/clean", self.meum("sessions"))
        self.assertTrue(idle.exists())

    def test_report_counts_results(self):
        self.assertIn("No hook calls", self.meum("report"))
        self.edit(OTHER)
        self.edit()
        self.assertIn("2 checked, 1 warned", self.meum("report"))


if __name__ == "__main__":
    unittest.main()
