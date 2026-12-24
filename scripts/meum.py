#!/usr/bin/env python3
"""meum: whose change is this?

`git status` says that something is uncommitted. meum also says which Claude Code session it belongs to.

  meum [PATH|NAME]   uncommitted changes by owner, active sessions, verdict FREE / UNCLEAR / CAREFUL
  meum all           every repository below the projects folder that has uncommitted changes
  meum sessions      active sessions and the repositories they work in
  meum report        how often the hook ran, warned and stopped, and how long it took
  meum hook          PreToolUse hook, called by Claude Code

Standard library only. Never changes a repository and never uses the network. See README.md.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import lru_cache
from pathlib import Path

HOME = Path.home()
PROJECTS = Path(os.environ.get("MEUM_PROJECTS", HOME / "Projects")).expanduser()
STATE = Path(os.environ.get("MEUM_STATE", HOME / ".local" / "state" / "meum")).expanduser()
LOG = STATE / "log.jsonl"
# Every profile (~/.claude, ~/.claude2 ...) works in the same repositories and writes to the same log.
_CONFIG = Path(os.environ.get("CLAUDE_CONFIG_DIR", HOME / ".claude"))
TRANSCRIPTS = sorted({d.resolve() for d in [_CONFIG / "projects", *HOME.glob(".claude*/projects")] if d.is_dir()})
SELF = os.environ.get("CLAUDE_CODE_SESSION_ID", "")

EDIT_TOOLS = {"Edit", "Write", "NotebookEdit", "MultiEdit"}
DEPTH = 3                  # how deep below PROJECTS a repository may lie
TAIL = 8_000_000           # bytes read from the end of a transcript for its title and the repositories it touched
SLACK = 3                  # seconds between a logged call and the file's modification time
RESEND = 1800              # seconds in which a stopped command may be sent again
KEEP_DAYS, LOG_LIMIT = 30, 5_000_000
PATH_RE = re.compile(r"(?:~|" + re.escape(str(HOME)) + r")/[A-Za-z0-9._/-]+")
RISKY_GIT = re.compile(
    r"\bgit\s+(?:-C\s+\S+\s+)?(checkout(?=\s+(?:[^\s;&|.-]\S*\s+)?(?:--|\.(?:[\s;&|/]|$)))|restore\b"
    r"|stash(?!\s+(?:list|show))\b|reset\s+--hard|clean\s+(?:-\w+\s+)*(?:-\w*f\w*|--force)|add\s+(?:-A|--all|\.(?=\s|$|;|&)))")
STASH_SAFE = {"pop", "apply", "list", "show", "drop", "clear", "branch", "create", "store"}
SEPARATOR = re.compile(r"&&|\|\||;|\||\n")


# ---------------------------------------------------------------- sessions
class Session:
    def __init__(self, sid):
        self.sid = sid
        self.mtime = 0.0
        self.edits = []      # (absolute path, time)
        self.repos = set()   # roots of the repositories it touched

    @property
    def me(self):
        return bool(SELF) and self.sid == SELF

    @property
    def short(self):
        return self.sid[:8]

    @property
    def title(self):
        return _title(self.sid)


def transcripts(pattern):
    return [f for root in TRANSCRIPTS for f in root.glob(pattern)]


def session_of(f):
    """Session of a transcript. Subagents live in <session>/subagents/, those of workflows even deeper."""
    parts = f.parts
    return parts[parts.index("subagents") - 1] if "subagents" in parts else f.stem


def tail_lines(f):
    try:
        with f.open("rb") as fh:
            end = fh.seek(0, os.SEEK_END)
            fh.seek(max(0, end - TAIL))
            lines = fh.read().split(b"\n")
    except OSError:
        return []
    return lines[1:] if end > TAIL else lines   # the first line is cut


@lru_cache(maxsize=None)
def _title(sid):
    title = ""
    for f in transcripts(f"*/{sid}.jsonl"):
        for line in tail_lines(f):
            if b'Title"' not in line:
                continue
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if o.get("type") == "custom-title" and o.get("customTitle"):
                return o["customTitle"]
            if o.get("type") == "ai-title":
                title = o.get("aiTitle") or title
    return title


def parse_time(s, fallback):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return fallback


def load_edits(hours):
    """Sessions with their Edit/Write calls, from meum's own log. It names the parent session of every call and has a few
    MB; the transcripts can have several GB, which does not fit into a hook's time limit."""
    cutoff, sessions = time.time() - hours * 3600, {}
    for e in read_log():
        if e.get("tool") in EDIT_TOOLS and e.get("file") and e.get("session") and e.get("ts", 0) >= cutoff:
            sessions.setdefault(e["session"], Session(e["session"])).edits.append((e["file"], e["ts"]))
    return sessions


def load_sessions(hours, active_min):
    """load_edits plus activity and touched repositories, from the end of the transcripts that grew in the last
    `active_min` minutes. Without a log: from all transcripts in the time window, including their edits."""
    sessions, now = load_edits(hours), time.time()
    with_edits = not LOG.is_file()
    for f in transcripts("**/*.jsonl"):
        try:
            mt = f.stat().st_mtime
        except OSError:
            continue
        if now - mt > max(hours * 3600, active_min * 60):
            continue
        s = sessions.setdefault(session_of(f), Session(session_of(f)))
        s.mtime = max(s.mtime, mt)
        if with_edits or now - mt < active_min * 60:
            read_activity(f, s, mt, with_edits)
    return sessions


def read_activity(f, s, last, with_edits):
    for line in tail_lines(f):
        if b'"tool_use"' not in line:
            continue
        try:
            o = json.loads(line)
        except ValueError:
            continue
        last = parse_time(o.get("timestamp"), last)
        for c in blocks(o):
            if c.get("type") != "tool_use":
                continue
            inp = c.get("input") or {}
            if c.get("name") == "Bash":
                for p in PATH_RE.findall(inp.get("command", "")):
                    s.repos.add(enclosing_repo(clean_path(p)))
            for key in ("file_path", "notebook_path", "path"):
                if isinstance(inp.get(key), str):
                    p = clean_path(inp[key])
                    s.repos.add(enclosing_repo(p))
                    if with_edits and c.get("name") in EDIT_TOOLS:
                        s.edits.append((p, last))
    s.repos.discard(None)


def blocks(o):
    content = (o.get("message") or {}).get("content")
    return [c for c in content if isinstance(c, dict)] if isinstance(content, list) else []


def clean_path(p):
    return os.path.normpath(os.path.expanduser(p))


@lru_cache(maxsize=None)
def enclosing_repo(path):
    """Nearest folder at or above `path` that has a .git, or None."""
    if os.path.exists(os.path.join(path, ".git")):
        return path
    parent = os.path.dirname(path)
    return None if parent in (path, str(HOME), "") else enclosing_repo(parent)


def last_editor(sessions, path):
    """(session, time) of the last edit of `path`, or of anything below it. If the file is older than the call, the call
    was refused or failed and does not count."""
    best, mtimes = None, {}
    prefix = path.rstrip("/") + "/"
    for s in sessions.values():
        for p, ts in s.edits:
            if p != path and not p.startswith(prefix):
                continue
            if p not in mtimes:
                mtimes[p] = mtime(p) or float("inf")   # deleted: any earlier call may have counted
            if ts <= mtimes[p] + SLACK and (best is None or ts > best[1]):
                best = (s, ts)
    return best


# ---------------------------------------------------------------- output helpers
def mtime(path):
    try:
        return os.stat(path).st_mtime
    except OSError:
        return None


def ago(ts):
    d = max(0, time.time() - ts)
    if d < 90:
        return f"{int(d)} s ago"
    if d < 5400:
        return f"{int(d // 60)} min ago"
    if d < 172800:
        return f"{d / 3600:.1f} h ago"
    return f"{int(d // 86400)} d ago"


def label(s):
    return "me" if s.me else f'{s.short} "{(s.title or "untitled")[:48]}"'


def short_path(p):
    p = str(p)
    for base, sign in ((PROJECTS, ""), (HOME, "~/")):
        if p.startswith(str(base) + "/"):
            return sign + p[len(str(base)) + 1:]
    return p


# ---------------------------------------------------------------- git
def git(root, *args, timeout=15):
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        return None
    return r.stdout if r.returncode == 0 else None


def repo_root(path):
    out = git(path, "rev-parse", "--show-toplevel")
    return Path(out.strip()) if out else None


def dirty(root):
    """[(status code, relative path)], or None if git failed."""
    out = git(root, "status", "--porcelain=v1", "-z")
    if out is None:
        return None
    items, parts, i = [], out.split("\0"), 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        if entry[0] in "RC":   # with -z the old path follows as a field of its own
            i += 1
        items.append((entry[:2], entry[3:]))
    return items


def classify(root, items, sessions):
    mine, others, unknown = [], [], []
    for code, rel in items:
        hit = last_editor(sessions, os.path.normpath(str(root / rel)))
        group = unknown if hit is None else mine if hit[0].me else others
        group.append((code, rel, hit))
    return mine, others, unknown


def all_repos():
    """Repositories up to DEPTH levels below PROJECTS; does not look inside a repository it found."""
    found, level = [], [PROJECTS]
    for _ in range(DEPTH):
        below = []
        for d in level:
            try:
                subs = [Path(e.path) for e in os.scandir(d) if e.is_dir(follow_symlinks=False)
                        and not e.name.startswith(".") and e.name != "node_modules"]
            except OSError:
                continue
            for s in subs:
                (found if (s / ".git").exists() else below).append(s)
        level = below
    return sorted(found)


# ---------------------------------------------------------------- commands
def find_target(arg):
    target = Path(arg or os.getcwd()).expanduser().resolve()
    if target.exists():
        return target
    if (PROJECTS / arg).exists():
        return PROJECTS / arg
    # The name alone is enough: the clone (.git is a folder) goes before its worktrees (.git is a file).
    same = sorted((d for d in all_repos() if d.name == arg), key=lambda d: not (d / ".git").is_dir())
    return same[0] if same else None


def cmd_repo(args):
    target = find_target(args.target)
    if target is None:
        print(f"{args.target}: not found.")
        return 1
    root = repo_root(target)
    if not root:
        print(f"{target}: not a git repository, so nothing here is versioned. Be careful when overwriting.")
        return 1
    sessions = load_sessions(args.hours, args.active)
    items = dirty(root)
    if items is None:
        print(f"{root}: git status failed.")
        return 1
    mine, others, unknown = classify(root, items, sessions)
    branch = (git(root, "branch", "--show-current") or "").strip() or "detached"
    counts = git(root, "rev-list", "--left-right", "--count", "@{u}...HEAD")
    behind, ahead = counts.split() if counts else ("", "")
    print(f"{root}  [{branch}]  " + (f"ahead {ahead}, behind {behind}" if counts else "no upstream"))
    if not items:
        print("  Working tree clean.")
    for title, group in (("OTHER SESSIONS", others), ("UNKNOWN", unknown), ("MINE", mine)):
        if group:
            print(f"  {title} ({len(group)}):")
        for code, rel, hit in group[: args.max]:
            mt = mtime(root / rel)
            who = f"  <- {label(hit[0])}, {ago(hit[1])}" if hit else f"  (changed {ago(mt)})" if mt else ""
            print(f"    {code} {rel}{who}")
        if len(group) > args.max:
            print(f"    ... {len(group) - args.max} more")
    stash = git(root, "stash", "list")
    if stash:
        print(f"  Stash: {len(stash.splitlines())}. Ask before touching it.")
    trees = [l[9:] for l in (git(root, "worktree", "list", "--porcelain") or "").splitlines()
             if l.startswith("worktree ")][1:]
    if trees:
        print(f"  Worktrees: {', '.join(trees)}")
    active = sorted((s for s in sessions.values() if not s.me and str(root) in s.repos
                     and time.time() - s.mtime < args.active * 60), key=lambda s: -s.mtime)
    if active:
        print(f"  Active in the last {args.active} min:")
        for s in active:
            print(f"    {label(s)}, {ago(s.mtime)}")
    print()
    if others:
        print(f"CAREFUL  {len(others)} change(s) belong to {'; '.join(sorted({label(h[0]) for _, _, h in others}))}.")
        print("         Stage only your own files by path; no stash, reset, checkout, clean or add -A.")
        print("         Better: ask the owner, or work in a git worktree.")
    elif unknown:
        print(f"UNCLEAR  {len(unknown)} change(s) of unknown origin: a shell command, a person, or older than "
              f"{args.hours:g} h. Treat them as someone else's work.")
    elif active:
        print("UNCLEAR  No foreign changes, but other sessions are active here right now.")
    else:
        print("FREE     No foreign changes and no other active session.")
    if not SELF:
        print("Note:    CLAUDE_CODE_SESSION_ID is not set, so no change can be shown as mine.")
    return 0


def cmd_sessions(args):
    sessions = load_sessions(args.hours, args.active)
    active = sorted((s for s in sessions.values() if time.time() - s.mtime < args.active * 60), key=lambda s: -s.mtime)
    if not active:
        print(f"No session in the last {args.active} min.")
    for s in active:
        repos = sorted(short_path(r) for r in s.repos)
        print(f"{s.short}  {ago(s.mtime):>12}  {(s.title or 'untitled')[:50]:<50}  {', '.join(repos[:5])}"
              + (" ..." if len(repos) > 5 else "") + ("  <- me" if s.me else ""))
    return 0


def cmd_all(args):
    if not PROJECTS.is_dir():
        print(f"{PROJECTS} does not exist. Set MEUM_PROJECTS to the folder that holds your repositories.")
        return 1
    sessions, repos, rows = load_sessions(args.hours, args.active), all_repos(), []
    with ThreadPoolExecutor(8) as pool:
        states = list(pool.map(dirty, repos))
    for d, items in zip(repos, states):
        if items is None:
            rows.append((short_path(d), "git status failed"))
        if not items:
            continue
        mine, others, unknown = classify(d, items, sessions)
        active = [s.short for s in sessions.values() if not s.me and str(d) in s.repos
                  and time.time() - s.mtime < args.active * 60]
        times = [m for m in (mtime(d / rel) for _, rel, _ in unknown) if m]
        text = f"{len(items):>3} open  mine {len(mine)}  others {len(others)}  unknown {len(unknown)}"
        text += f" (newest {ago(max(times))})" if times else ""
        owners = sorted({h[0].short for _, _, h in others})
        text += "  owners: " + ", ".join(owners) if owners else ""
        text += "  active: " + ", ".join(active) if active else ""
        rows.append((short_path(d), text))
    if not rows:
        print("Every repository is clean.")
    width = max((len(name) for name, _ in rows), default=0)
    for name, text in rows:
        print(f"{name:<{width}}  {text}")
    return 0


def cmd_report(args):
    entries = [e for e in read_log() if e.get("ts", 0) >= time.time() - args.days * 86400]
    print(f"Last {args.days:g} days, from {LOG}")
    if not entries:
        print("No hook calls.")
        return 0

    def times(group):
        v = sorted(e.get("ms", 0) for e in group)
        return f"median {v[len(v) // 2]} ms, 95 % under {v[int(0.95 * (len(v) - 1))]} ms" if v else "none"

    count = Counter(e.get("result") for e in entries)
    edits = [e for e in entries if e.get("tool") != "Bash"]
    warned = [e for e in edits if str(e.get("result")).startswith("warn")]
    risky = [e for e in entries if e.get("tool") == "Bash"]
    print(f"Sessions:  {len({e.get('session') for e in entries})}")
    if edits:
        print(f"Edits:     {len(edits)} checked, {len(warned)} warned ({100 * len(warned) / len(edits):.1f} %); {times(edits)}")
    if risky:
        print(f"Risky git: {len(risky)} checked, {count['git-stop']} stopped, {count['git-resent']} sent again on purpose; "
              f"{times(risky)}")
    print("Results:   " + ", ".join(f"{k} {n}" for k, n in count.most_common()))
    if count["error"]:
        print(f"Errors:    {count['error']}, see \"result\": \"error\" in the log")
    return 0


# ---------------------------------------------------------------- log and state
def read_log():
    try:
        raw = LOG.read_bytes()
    except OSError:
        return
    for line in raw.split(b"\n"):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            yield e


def write_log(entry):
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        if LOG.is_file() and LOG.stat().st_size > LOG_LIMIT:
            recent = [e for e in read_log() if e.get("ts", 0) > time.time() - KEEP_DAYS * 86400]
            new = LOG.with_suffix(f".{os.getpid()}")
            new.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in recent), encoding="utf-8")
            new.replace(LOG)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"meum: cannot write the log: {e}", file=sys.stderr)


def read_state(f):
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_state(f, data):
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError as e:
        print(f"meum: cannot write {f}: {e}", file=sys.stderr)


def first_check(tool_use_id):
    """True for the first hook that checks this call. If meum is set up twice, one hook would let a resent command pass
    and the other would stop it again."""
    if not tool_use_id:
        return True
    d = STATE / "calls"
    try:
        d.mkdir(parents=True, exist_ok=True)
        for old in d.iterdir():
            if time.time() - old.stat().st_mtime > 600:
                old.unlink()
    except OSError:
        pass                                       # another hook is tidying up
    try:
        (d / re.sub(r"[^A-Za-z0-9_-]", "_", tool_use_id)).open("x").close()
    except FileExistsError:
        return False
    except OSError as e:
        print(f"meum: cannot note the call: {e}", file=sys.stderr)
    return True


# ---------------------------------------------------------------- hook
def check_edit(data, args):
    """Would this edit touch uncommitted work that is not mine? (result, log fields, message or None)"""
    inp = data.get("tool_input") or {}
    raw = inp.get("file_path") or inp.get("notebook_path")
    if not raw:
        return "no-path", {}, None
    path = clean_path(raw)
    extra = {"file": path}
    mt = mtime(path)
    if mt is None:
        return "new", extra, None
    root = repo_root(os.path.dirname(path))
    if not root:
        return "no-git", extra, None
    rel = os.path.relpath(os.path.realpath(path), root)
    if not (git(root, "status", "--porcelain=v1", "--", rel, timeout=5) or "").strip():
        return "clean", extra, None
    edits = load_edits(args.hours)
    mine = max((ts for p, ts in edits[SELF].edits if p == path), default=None) if SELF in edits else None
    if mine is not None and mt <= mine + SLACK:
        return "mine", extra, None
    hit = last_editor(edits, path)
    other = bool(hit and not hit[0].me and hit[1] >= mt - SLACK)
    if not other and changed_by_my_shell(path, root, mt):
        return "mine-shell", extra, None
    seen_file = STATE / "seen" / f"{re.sub(r'[^A-Za-z0-9_-]', '_', SELF)}.json"
    seen = read_state(seen_file)
    if abs(seen.get(path, -1) - mt) < 0.001:
        return "repeated", extra, None             # this version of this file was already reported to this session
    write_state(seen_file, {**seen, path: mt})
    if other:
        result, who = "warn-other", f"session {label(hit[0])}, {ago(hit[1])}"
        tip = "Ask the owner or work in a git worktree."
    elif mine is not None:
        result, who = "warn-after-me", f"someone after my last edit (shell, person or other session), {ago(mt)}"
        tip = "Read the file again before writing."
    else:
        result, who = "warn-unknown", f"unknown origin (shell, person, or older than {args.hours:g} h), {ago(mt)}"
        tip = "Treat it as someone else's work: keep the changes, do not overwrite them."
    return result, extra, f"meum: {rel} in {root.name} has uncommitted changes that are not mine: {who}. {tip}"


def changed_by_my_shell(path, root, mt):
    """Does the last change (mt) fall into one of my Bash commands that names the file? A command counts from its start to
    its result; it names the file by full or repository path or, from 6 characters on, by file name."""
    base = os.path.basename(path)
    names = [path, os.path.relpath(path, root)] + ([base] if len(base) >= 6 else [])
    raw_names = {json.dumps(n, ensure_ascii=a)[1:-1].encode() for n in names for a in (True, False)}
    for f in transcripts(f"*/{SELF}.jsonl") + transcripts(f"*/{SELF}/subagents/**/*.jsonl"):
        pending, last = {}, 0.0
        try:
            st = f.stat()
            if st.st_mtime < mt - SLACK or getattr(st, "st_birthtime", 0) > mt + SLACK:
                continue                               # ended before or began after the change
            raw = f.read_bytes()
        except OSError:
            continue
        if not any(n in raw for n in raw_names):
            continue
        for line in raw.split(b"\n"):
            use = b'"tool_use"' in line and b'"Bash"' in line and any(n in line for n in raw_names)
            result = bool(pending) and b'"tool_result"' in line and any(i.encode() in line for i in pending)
            if not (use or result):
                continue
            try:
                o = json.loads(line)
            except ValueError:
                continue
            last = parse_time(o.get("timestamp"), last)
            for c in blocks(o):
                if c.get("type") == "tool_use" and c.get("name") == "Bash":
                    if any(n in (c.get("input") or {}).get("command", "") for n in names):
                        pending[c.get("id") or ""] = last
                elif c.get("type") == "tool_result" and c.get("tool_use_id") in pending:
                    if "running in background" in json.dumps(c.get("content"), ensure_ascii=False):
                        continue                       # still running, counts until now
                    if pending.pop(c["tool_use_id"]) - SLACK <= mt <= last + SLACK:
                        return True
        if any(start - SLACK <= mt for start in pending.values()):
            return True
    return False


def git_folder(cmd, m, cwd):
    """Folder in which the git command at match `m` runs: git -C, else the last cd, else cwd."""
    c = re.match(r"git\s+-C\s+(\S+)", cmd[m.start():])
    cds = re.findall(r"(?:^|[;&|\n])\s*cd\s+([^\s;&|]+)", cmd[:m.start()])
    d = c.group(1) if c else cds[-1] if cds else "."
    return os.path.normpath(os.path.join(cwd or os.getcwd(), os.path.expanduser(d.strip("\"'"))))


def affected(op, rest, folder, root):
    """Uncommitted changes that this git command would stage or throw away."""
    items = dirty(root) or []
    words = [t.strip("\"'") for t in rest.split() if not t.startswith("-")]
    if op.startswith("reset"):
        items = [i for i in items if i[0] != "??"]     # reset --hard keeps untracked files
    elif op.startswith("clean"):
        items = [i for i in items if i[0] == "??"]     # clean removes only untracked files
    if op.startswith("stash"):
        # Only a plain `stash push <path>` names paths; with a message or `save`, words may be text.
        words = words[1:] if words[:1] == ["push"] and not re.search(r"(?:^|\s)(?:-\w*m|--message)", rest) else []
    elif op == "checkout" and "--" in rest.split():
        words = [w.strip("\"'") for w in rest.split()[rest.split().index("--") + 1:]]
    paths = [os.path.relpath(os.path.join(folder, w), root) for w in words]
    if paths and "." not in words and not op.startswith(("add", "reset")):
        items = [i for i in items if any(i[1] == p or i[1].startswith(p.rstrip("/") + "/") for p in paths)]
    return items


def check_git(data, args, matches):
    """Would these git commands stage or throw away work that is not mine? (result, log fields, message or None)"""
    cmd, sessions, found, ops = data["tool_input"]["command"], None, [], []
    for m in matches:
        op = " ".join(m.group(1).split())
        rest = SEPARATOR.split(cmd[m.end():])[0]
        if op.startswith("stash") and next((w for w in rest.split() if not w.startswith("-")), "") in STASH_SAFE:
            continue
        if op.startswith("restore") and "--staged" in rest.split() and "--worktree" not in rest.split():
            continue                                   # only unstages, nothing is lost
        folder = git_folder(cmd, m, data.get("cwd"))
        root = repo_root(folder) if os.path.isdir(folder) else None
        items = affected(op, rest, folder, root) if root else []
        if not items:
            continue
        sessions = load_edits(args.hours) if sessions is None else sessions
        _, others, unknown = classify(root, items, sessions)
        if others or unknown:
            ops.append(op)
            found += [(root, x) for x in others + unknown]
    extra = {"ops": ops, "others": sum(1 for _, x in found if x[2]), "unknown": sum(1 for _, x in found if not x[2])}
    if not found:
        return "git-ok", extra, None
    stopped_file, now = STATE / "stopped.json", time.time()
    stopped = {k: v for k, v in read_state(stopped_file).items() if now - v < RESEND}
    key = hashlib.sha256(f"{SELF}\0{cmd}".encode()).hexdigest()
    if stopped.pop(key, None):
        write_state(stopped_file, stopped)
        return "git-resent", extra, None
    write_state(stopped_file, {**stopped, key: now})
    staging = all(o.startswith("add") for o in ops)
    shown = [f"{rel} ({label(hit[0]) if hit else 'unknown, ' + ago(mtime(root / rel) or now)})"
             for root, (_, rel, hit) in found[:5]] + ([f"{len(found) - 5} more"] if len(found) > 5 else [])
    return "git-stop", extra, (
        f"meum: `git {', '.join(dict.fromkeys(ops))}` would {'stage' if staging else 'discard or overwrite'} "
        f"{len(found)} change(s) that are not mine: {'; '.join(shown)}. "
        + ("Stage only your own files by path." if staging else "Limit the command to your own paths or ask the owner.")
        + " If it is meant to include them, send the same command again unchanged; it then passes once.")


def cmd_hook(args):
    global SELF
    start = time.time()
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    bash = data.get("tool_name") == "Bash"
    matches = list(RISKY_GIT.finditer((data.get("tool_input") or {}).get("command", ""))) if bash else []
    if (bash and not matches) or not first_check(data.get("tool_use_id")):
        return 0
    SELF = data.get("session_id") or SELF
    entry = {"ts": round(start, 3), "session": SELF, "tool": data.get("tool_name")}
    try:
        result, extra, message = check_git(data, args, matches) if bash else check_edit(data, args)
    except Exception as e:                             # fail loudly, but never block
        write_log({**entry, "result": "error", "error": repr(e)[:200], "ms": int((time.time() - start) * 1000)})
        print(f"meum: {e!r}", file=sys.stderr)
        return 1
    write_log({**entry, **extra, "result": result, "ms": int((time.time() - start) * 1000)})
    if message:
        out = {"hookEventName": "PreToolUse"}
        out.update({"permissionDecision": "deny", "permissionDecisionReason": message} if bash
                   else {"additionalContext": message})
        print(json.dumps({"systemMessage": message, "hookSpecificOutput": out}, ensure_ascii=False))
    return 0


def main():
    ap = argparse.ArgumentParser(prog="meum", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", nargs="?", help="path or name of a repository, or: all, sessions, report, hook")
    ap.add_argument("--hours", type=float, default=72, help="how far back edits are attributed (default 72)")
    ap.add_argument("--active", type=int, default=30, help="minutes in which a session counts as active (default 30)")
    ap.add_argument("--max", type=int, default=15, help="files shown per group (default 15)")
    ap.add_argument("--days", type=float, default=14, help="time window of the report (default 14)")
    args = ap.parse_args()
    commands = {"all": cmd_all, "sessions": cmd_sessions, "report": cmd_report, "hook": cmd_hook}
    # The hook runs in any folder and must never mean a folder that happens to be called "hook".
    if args.target == "hook" or (args.target in commands and not Path(args.target).exists()):
        return commands[args.target](args)
    return cmd_repo(args)


if __name__ == "__main__":
    sys.exit(main())
