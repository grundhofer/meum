---
name: meum
description: Shows whose uncommitted changes are in a git repository and which Claude Code sessions are working in it. Use before writing, staging or cleaning up in a repository that several sessions share, after a message that starts with "meum:", and for questions such as "who is working on what right now?".
---

# Whose change is this?

```
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/meum.py" <path or name>   changes by owner, active sessions, verdict
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/meum.py" all              every repository with uncommitted changes
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/meum.py" sessions         active sessions and their repositories
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/meum.py" report           how often the hook warned and stopped
```

- **FREE:** go ahead.
- **UNCLEAR or CAREFUL:** keep the changes. Stage only your own files by path; no `stash`, `reset --hard`,
  `checkout --`, `clean` or `add -A`. Better: work in a `git worktree`, or ask the other session or the user.
- **A stopped git command:** find out whose files the message names. Send the same command again only if it is meant to
  include them.
