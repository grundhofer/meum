# Meum

**Whose change is this?** You run several Claude Code sessions in the same repositories. One of them runs `git add -A` and
commits the half-finished work of another, or `git checkout -- .` throws it away. `git status` tells Claude that
something is uncommitted. Meum tells it whose it is. The name is Latin for "mine", from *meum et tuum*, mine and thine.

## What it does

- **Before an edit:** if the file has uncommitted changes from another session, or of unknown origin, Claude gets one
  sentence about it. The edit is not blocked. Your own changes, clean files and new files stay silent.
- **Before a risky git command** (`add -A`, `add .`, `stash`, `reset --hard`, `checkout --`, `restore`, `clean -f`): if it
  would stage or discard changes that are not the session's own, meum stops it once and names the files and their owners.
  Sending the same command again within 30 minutes lets it pass.
- **On request:** ask Claude "whose changes are these?" or "who is working on what?", and the skill shows the changes of a
  repository by owner, the active sessions, and a verdict: FREE, UNCLEAR or CAREFUL.

Subagents count as part of the session that started them, including those of workflows.

## Install

You need Python 3.9 or later as `python3`, and Git. Tested on macOS; Linux should work, Windows is untested.

```
claude plugin marketplace add grundhofer/meum
claude plugin install meum@meum
```

Open sessions load it with `/reload-plugins`. To see all repositories at once, meum looks three levels deep into
`~/Projects`. If yours are elsewhere, set the folder in `~/.claude/settings.json`:

```
{ "env": { "MEUM_PROJECTS": "~/code" } }
```

For your own terminal, clone the repository and link `scripts/meum.py` into your `PATH`. Then `meum`, `meum shop`,
`meum all`, `meum sessions` and `meum report` work there too.

## What it reads, stores and sends

- **Sends:** nothing. Meum has no network access of any kind, no telemetry and no dependencies. It is one readable Python
  file, [scripts/meum.py](scripts/meum.py).
- **Runs:** two PreToolUse hooks, one for Edit, Write, NotebookEdit and MultiEdit, one for Bash. They call only `git`, and
  only to read: `rev-parse`, `status`, `branch`, `rev-list`, `stash list`, `worktree list`.
- **Reads:** the input of the tool call it checks, and the Claude Code transcripts on your computer
  (`~/.claude*/projects`). It takes from them session titles, the paths of files a session worked with, and
  whether one of the session's own shell commands changed the file in question.
- **Stores:** in `~/.local/state/meum`, readable only on your computer: time, session ID, tool, file path, result
  and duration of each checked call, and for 30 minutes a hash of each stopped command. It stores no file contents and
  no command text. Above 5 MB the log drops everything
  older than 30 days. `rm -r ~/.local/state/meum` deletes it all.
- **Changes:** nothing in your repositories, and no permission settings. It can only stop a command, never allow one.

## Limits

- It sees only sessions on the same computer.
- Changes by shell commands, formatters and people have no recorded owner. Meum recognizes a session's own shell command if
  it names the file; everything else counts as unknown and is treated like someone else's work.
- It is a guard against accidents, not a security boundary. A git command hidden in a script passes unnoticed.
- If a check fails or takes longer than its time limit (10 or 15 seconds), Claude Code runs the tool call unchecked.

## Develop

`python3 -m unittest discover tests` runs the tests, with the standard library only. Installed copies get a change when
`version` in `.claude-plugin/plugin.json` goes up.

## License

[GPL-3.0](LICENSE)
