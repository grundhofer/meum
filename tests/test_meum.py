"""python3 -m unittest discover tests — ruft bin/meum wie Claude Code auf, mit eigenem HOME."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

MEUM = Path(__file__).resolve().parent.parent / "bin" / "meum"
ICH, ANDERE = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


class Meum(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.projects = self.home / "Projects"
        self.logs = self.home / ".claude" / "projects" / "p"
        self.logs.mkdir(parents=True)
        self.app = self.repo("android-apps/hausakte")

    def repo(self, name):
        d = self.projects / name
        d.mkdir(parents=True)
        (d / "a.txt").write_text("alt")
        for c in (["init", "-q"], ["add", "a.txt"],
                  ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", str(d), *c], check=True)
        return d

    def run_meum(self, *args, stdin=None, sid=ICH):
        env = {"HOME": str(self.home), "PATH": os.environ["PATH"], "CLAUDE_CODE_SESSION_ID": sid}
        r = subprocess.run([sys.executable, str(MEUM), *args], input=stdin, env=env, cwd=self.home,
                           capture_output=True, text=True)
        self.assertEqual(r.stderr, "")
        return r.stdout

    def hook(self, tool, inp, sid=ICH, tid=None):
        self.calls = getattr(self, "calls", 0) + 1
        tid = tid or f"aufruf{self.calls}"
        out = self.run_meum("hook", "--modus", "stoppen", sid=sid, stdin=json.dumps(
            {"tool_name": tool, "tool_input": inp, "session_id": sid, "tool_use_id": tid, "cwd": str(self.app)}))
        return json.loads(out)["hookSpecificOutput"] if out else None

    def edit(self, sid, path, tid):
        """Eine Sitzung ändert eine Datei: erst läuft der Hook, dann entsteht der neue Stand."""
        out = self.hook("Edit", {"file_path": str(path)}, sid, tid)
        path.write_text(tid)
        return out

    def log(self, where, name, inp, tid="x", ts=None):
        f = self.logs / where
        f.parent.mkdir(parents=True, exist_ok=True)
        when = datetime.fromtimestamp(ts or time.time(), timezone.utc).isoformat()
        with f.open("a") as fh:
            fh.write(json.dumps({"timestamp": when, "message": {"content": [
                {"type": "tool_use", "name": name, "id": tid, "input": inp}]}}) + "\n")

    def test_eigene_aenderung_ist_stumm(self):
        self.edit(ICH, self.app / "a.txt", "t1")
        self.assertIsNone(self.edit(ICH, self.app / "a.txt", "t2"))

    def test_fremde_aenderung_warnt(self):
        self.edit(ANDERE, self.app / "a.txt", "t1")
        out = self.edit(ICH, self.app / "a.txt", "t2")
        self.assertIn("Sitzung 22222222", out["additionalContext"])

    def test_unbekannte_aenderung_warnt(self):
        (self.app / "a.txt").write_text("neu")
        self.assertIn("unbekannter Herkunft", self.edit(ICH, self.app / "a.txt", "t1")["additionalContext"])

    def test_bash_eines_workflow_helfers_gehoert_mir(self):
        self.log(f"{ICH}/subagents/workflows/wf_1/agent-a.jsonl", "Bash",
                 {"command": f"sed -i x {self.app}/a.txt"})
        (self.app / "a.txt").write_text("neu")
        self.assertIsNone(self.edit(ICH, self.app / "a.txt", "t1"))

    def test_git_bremse_stoppt_einmal(self):
        self.edit(ANDERE, self.app / "a.txt", "t1")
        cmd = {"command": f"git -C {self.app} add -A"}
        self.assertEqual(self.hook("Bash", cmd)["permissionDecision"], "deny")
        self.assertIsNone(self.hook("Bash", cmd))
        self.assertEqual(self.hook("Bash", cmd)["permissionDecision"], "deny")

    def test_doppelter_hook_prueft_einen_aufruf_nur_einmal(self):
        (self.app / "a.txt").write_text("neu")
        cmd = {"command": f"git -C {self.app} add -A"}
        self.assertEqual(self.hook("Bash", cmd, tid="x1")["permissionDecision"], "deny")
        self.assertIsNone(self.hook("Bash", cmd, tid="x1"))
        self.assertIsNone(self.hook("Bash", cmd, tid="x2"))    # bewusst wiederholt: beide lassen durch
        self.assertIsNone(self.hook("Bash", cmd, tid="x2"))

    def test_hook_auch_neben_einem_ordner_namens_hook(self):
        (self.home / "hook").mkdir()
        (self.app / "a.txt").write_text("neu")
        self.assertIsNotNone(self.hook("Bash", {"command": f"git -C {self.app} add -A"}))

    def test_git_bremse_stoppt_unbekanntes(self):
        (self.app / "a.txt").write_text("neu")
        self.assertEqual(self.hook("Bash", {"command": "git checkout -- a.txt"})["permissionDecision"], "deny")

    def test_abgelehnter_versuch_macht_die_datei_nicht_zu_meiner(self):
        self.edit(ANDERE, self.app / "a.txt", "t1")
        alt = time.time() - 60
        os.utime(self.app / "a.txt", (alt, alt))
        state = self.home / ".local/state/meum/hook.jsonl"
        e = json.loads(state.read_text())
        state.write_text(json.dumps({**e, "ts": alt}) + "\n")
        self.hook("Edit", {"file_path": str(self.app / "a.txt")}, ICH, "t2")   # danach schreibt niemand
        out = self.hook("Bash", {"command": f"git -C {self.app} add -A"})
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("22222222", out["permissionDecisionReason"])

    def test_sitzung_im_zweiten_profil_wird_gesehen(self):
        self.logs = self.home / ".claude2" / "projects" / "p"
        self.log(f"{ANDERE}.jsonl", "Bash", {"command": f"cd {self.app} && ls"})
        self.assertIn("22222222", self.run_meum("hausakte"))

    def test_git_bremse_laesst_eigenes_durch(self):
        self.edit(ICH, self.app / "a.txt", "t1")
        self.assertIsNone(self.hook("Bash", {"command": f"cd {self.app} && git add ."}))

    def test_alle_findet_apps_im_sammelordner(self):
        (self.app / "a.txt").write_text("neu")
        self.repo("android-apps/schlaf")
        out = self.run_meum("alle")
        self.assertIn("android-apps/hausakte", out)
        self.assertNotIn("schlaf", out)

    def test_name_allein_findet_den_klon_vor_dem_worktree(self):
        wt = self.projects / "a-worktrees" / "hausakte"
        subprocess.run(["git", "-C", str(self.app), "worktree", "add", "-q", str(wt)], check=True)
        self.assertIn(f"■ {self.app} ", self.run_meum("hausakte"))

    def test_aktive_sitzung_nur_bei_ihrer_app(self):
        schlaf = self.repo("android-apps/schlaf")
        self.log(f"{ANDERE}.jsonl", "Bash", {"command": f"cd {schlaf} && ls"})
        self.assertIn("22222222", self.run_meum("schlaf"))
        self.assertNotIn("22222222", self.run_meum("hausakte"))

    def test_ohne_hook_protokoll_zaehlen_die_sitzungsprotokolle(self):
        self.log(f"{ANDERE}.jsonl", "Edit", {"file_path": str(self.app / "a.txt")})
        (self.app / "a.txt").write_text("neu")
        self.assertIn("FREMD (1)", self.run_meum("hausakte"))


if __name__ == "__main__":
    unittest.main()
