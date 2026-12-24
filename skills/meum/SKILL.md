---
name: meum
description: Zeigt, wem offene Änderungen in einem Git-Repo gehören und welche Claude-Sitzungen gerade darin arbeiten. Verwenden vor dem Schreiben, Stagen oder Aufräumen in einem Repo, das mehrere Sitzungen teilen, nach einer Meldung „meum: …“ und bei Fragen wie „wer arbeitet gerade woran?“.
---

# meum

```
meum <pfad|name>   offene Änderungen nach Besitzer, aktive Sitzungen, Urteil FREI / UNKLAR / VORSICHT
meum alle          alle Repos mit offenen Änderungen
meum sitzungen     aktive Sitzungen und ihre Repos
```

- **FREI:** arbeiten.
- **UNKLAR oder VORSICHT:** Änderungen erhalten. Nur eigene Dateien per Pfad stagen; kein `stash`, `reset --hard`,
  `checkout --`, `clean` oder `add -A`. Besser in einem `git worktree` arbeiten oder die andere Sitzung fragen.
- **Gestoppter git-Befehl:** erst prüfen, wem die genannten Dateien gehören. Denselben Befehl nur dann unverändert
  wiederholen, wenn er diese Änderungen wirklich treffen soll.
