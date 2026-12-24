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
- **On request:** the skill shows the changes of a repository by owner, the active sessions, and a verdict: FREE,
  UNCLEAR or CAREFUL.

Subagents count as part of the session that started them, including those of workflows.

Things to ask Claude:

- "Whose uncommitted changes are in this repository?"
- "Which sessions are working on what right now?"
- "Is it safe to clean up the shop repository?"
- "How often did meum warn or stop something in the last two weeks?"

## Install

You need Python 3.9 or later as `python3`, and Git. Tested on macOS; Linux should work, Windows is untested.

```
claude plugin marketplace add grundhofer/meum
claude plugin install meum@meum
```

Open sessions load it with `/reload-plugins`. Meum knows only changes made while it is installed. To see all repositories at once, meum looks three levels deep into
`~/Projects`. If yours are elsewhere, set the folder in `~/.claude/settings.json`:

```
{ "env": { "MEUM_PROJECTS": "~/code" } }
```

For your own terminal, clone the repository and link `scripts/meum.py` into your `PATH`. Then `meum`, `meum shop`,
`meum all`, `meum sessions` and `meum report` work there too.

## What it reads, stores and sends

- **Sends:** nothing. Meum has no network access of any kind, no telemetry and no dependencies. It is one readable Python
  file, [scripts/meum.py](scripts/meum.py).
- **Runs:** hooks before Edit, Write, NotebookEdit, MultiEdit and Bash, and one after Bash. They call only `git`, and only
  to read: `rev-parse`, `status`, `branch`, `rev-list`, `stash list`, `worktree list`.
- **Reads:** what Claude Code hands to these hooks: session ID, folder, the tool's input, and which files a shell command
  changed. It does not open conversations, transcripts or Claude's memory.
- **Stores:** in `~/.local/state/meum`, on your computer only: time, session ID, tool, file paths, result and duration of
  each checked call, when a session last worked in which repository, and for 30 minutes a hash of each stopped command.
  It stores no file contents and no command text. Above 5 MB the log drops everything older than 30 days.
  `rm -r ~/.local/state/meum` deletes it all.
- **Changes:** nothing in your repositories, and no permission settings. It can only stop a command, never allow one.

## Limits

- It sees only sessions on the same computer.
- A file changed by a shell command counts as the session's own if the command names it or Claude Code reports it. Changes
  by background commands, some formatters and people have no recorded owner. They count as unknown and are treated like
  someone else's work.
- It is a guard against accidents, not a security boundary. A git command hidden in a script passes unnoticed.
- If a check fails or takes longer than its time limit (10 or 15 seconds), Claude Code runs the tool call unchecked.

## Help

A warning looks wrong? `meum report` shows the counts, and `~/.local/state/meum/log.jsonl` holds the reason for every
check in `result`. Please [open an issue](https://github.com/grundhofer/meum/issues). Report a security problem privately
through [Security > Report a vulnerability](https://github.com/grundhofer/meum/security/advisories/new).

To switch it off: `claude plugin disable meum@meum`.

## Develop

`python3 -m unittest discover tests` runs the tests, with the standard library only. Installed copies get a change when
`version` in `.claude-plugin/plugin.json` goes up.

## License

[GPL-3.0](LICENSE)
