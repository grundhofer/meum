# meum

**Wem gehört diese Änderung?** Lateinisch „meins“, von *meum et tuum*, mein und dein. Ein Claude-Code-Plugin für alle,
bei denen mehrere Sitzungen gleichzeitig in denselben Repos arbeiten.

## Einrichten

Nötig sind Python ab 3.9, Git und Zugriff auf dieses private Repository (SSH-Schlüssel oder `gh auth login` und
`gh auth setup-git`). Getestet auf macOS.

```
claude plugin marketplace add grundhofer/meum
claude plugin install meum@meum
```

Laufende Sitzungen laden es mit `/reload-plugins`. Neuer Stand: `claude plugin marketplace update meum`, dann
`claude plugin update meum@meum`. Liegen die Repos nicht in `~/Projects`, kommt der Ordner in die `settings.json`:
`"env": { "MEUM_PROJECTS": "/pfad/zu/den/repos" }`.

Für das eigene Terminal: `ln -s <klon>/bin/meum ~/.local/bin/meum`.

## Befehle

Lagebild vor dem Schreiben in ein Repo. `git status` sagt, *dass* etwas offen ist;
`meum` sagt zusätzlich, *wem* es gehört. Wer welche Datei geändert hat, steht im Protokoll des eigenen Hooks
(`~/.local/state/meum/hook.jsonl`); Titel, Aktivität und berührte Repos kommen aus dem Ende der
Claude-Code-Sitzungsprotokolle aller Profile (`~/.claude*/projects`). Helfer zählen zu ihrer Elternsitzung, auch die
von Workflows.

```
meum [PFAD|ORDNER]   Repo-Lagebild + Urteil FREI / UNKLAR / VORSICHT
meum sitzungen       aktive Sitzungen mit Titel und berührten Repos
meum alle            alle Repos unter ~/Projects mit offenen Änderungen
meum gedaechtnis     Memory prüfen: Index, Frontmatter, tote Pfade, Links
```

Repos dürfen bis zu drei Ebenen unter `~/Projects` liegen (`android-apps/<app>`). Der Name allein genügt:
`meum hausakte` findet den Klon, auch wenn es daneben Worktrees gleichen Namens gibt.

Optionen: `--stunden 72` (Zeitfenster der Zuordnung), `--aktiv 30` (Minuten),
`--max 15`, `--zeile 200`. Umgebung: `MEUM_PROJECTS`, `MEUM_MEMORY`.

Die eigene Sitzung erkennt `meum` an `CLAUDE_CODE_SESSION_ID`.

## Hook

`hooks/hooks.json` trägt `meum hook` als PreToolUse-Hook auf `Edit|Write|NotebookEdit|MultiEdit` ein. Nur warnen, nie
blockieren. Steht zusätzlich noch ein Eintrag in `settings.json`, prüft nur der schnellere der beiden.

- Zieldatei sauber, neu, außerhalb von git oder zuletzt von mir geändert → stumm, ~0,1 s.
- Offene Änderungen einer anderen Sitzung, unbekannter Herkunft oder nach meinem letzten
  Edit → ein Satz (~70 Token) als Kontext für das Modell + Hinweis im UI, 0,2–2 s.
- Ein Aufruf zählt nur, wenn die Datei danach wirklich neu geschrieben wurde: Ein abgelehnter Edit macht fremde Arbeit
  nicht zu meiner.
- Die Zuordnung liest nie alle Sitzungsprotokolle (Dez. 2026: 5,8 GB in 72 h). Das dauerte zuletzt 46 s; über der
  Zeitgrenze bricht Claude Code den Hook ab, und der Befehl läuft ungeprüft.
- Seit 2026-11-27 (Bilanz: 19 % Warnungen, Ziel ≤ 5 %) stumm, weil meist Fehlalarm:
  - `meins-bash`: Die letzte Änderung fällt in einen eigenen Bash-Befehl derselben Sitzung, der die Datei nennt
    (voller oder repo-relativer Pfad, Dateiname ab 6 Zeichen), gerechnet vom Start bis zum Ergebnis ±3 s;
    ein Hintergrundbefehl zählt als laufend. Gilt nicht, wenn eine andere Sitzung die Datei danach bearbeitet hat.
  - `still-wiederholt`: Dieser Stand (mtime) dieser Datei wurde der Sitzung schon gemeldet; gemerkt in
    `~/.local/state/meum/gewarnt/<sitzung>.json`. Ändert sich die Datei wieder, warnt der Hook erneut.
- Abschalten: `claude plugin disable meum@meum`.
- Jeder Aufruf landet in `~/.local/state/meum/hook.jsonl` (Zeit, Sitzung, Datei, Ergebnis,
  Dauer; kein Kontext, keine Token). Andere Stelle: `MEUM_STATE`.

### Git-Hook (Bash)

Zweiter Eintrag, Matcher `Bash`: `meum hook --modus stoppen`.

- Gewöhnliche Bash-Befehle: stumm, kein Protokoll, ~40–80 ms Python-Start.
- Riskante git-Befehle (`add -A`/`.`, `stash`, `reset --hard`, `checkout --`, `restore`,
  `clean -f`; Repo aus `git -C`, letztem `cd` oder cwd) werden nur dann beanstandet, wenn sie
  fremde oder unklare offene Änderungen erfassen würden. Pfadangaben grenzen ein;
  `stash list/pop/apply` und `restore --staged` gelten als harmlos.
- Modus `stoppen`: erster Versuch wird mit Begründung abgelehnt; derselbe Befehl binnen
  30 min erneut gesendet geht durch (Zustand: `~/.local/state/meum/gestoppt.json`).
  Modus `warnen`: Hinweis erst nach der Ausführung — für destruktive Befehle zu spät.
- Typischer Fehlalarm: eigene per Bash erzeugte Dateien gelten als „unbekannt“.

## Auswertung

`meum bilanz [--tage 14]` beantwortet vier Fragen:

1. **Kosten** — Aufrufe, Warnquote (Ziel ≤ 5 %), Dauer stumm (Ziel p95 < 300 ms),
   wiederholte Warnungen.
2. **Präzision** — „unbekannt“-Warnungen, bei denen dieselbe Sitzung die Datei vorher
   per Bash berührte (wahrscheinlich Fehlalarm).
3. **Wirkung** — was die Sitzung in den 10 Aufrufen nach der Warnung tat: reagiert
   (Read der Datei, SendMessage, AskUserQuestion, EnterWorktree), mitcommittet?
   (`git add -A`/`.`/Datei, `commit -a`) oder nichts Erkennbares.
4. **Lücke** — riskante git-Befehle per Bash (`add -A`, `stash`, `reset --hard`,
   `checkout --`, `restore`, `clean -f`), getrennt nach eigenem Worktree und geteiltem Baum.

## Grenzen

- Änderungen per Bash (`sed -i`, Heredoc, Generatoren, Formatter) und von Menschen
  tauchen nicht in Edit/Write-Aufrufen auf → Gruppe UNBEKANNT, mit Dateialter.
- Ob eine Sitzung ein Repo „berührt“, wird aus Pfaden in Edit/Write/Read und Bash-Befehlen am Ende ihres Protokolls
  (8 MB) geschätzt; ein `cd foo && …` mit relativem Pfad entgeht ihm.
- `meum` sieht nur Sitzungen auf demselben Rechner.
- Nur lesend. Schreibt, staged und committet nichts.

## Entwickeln

`python3 -m unittest discover tests` (nur Standardbibliothek). Installierte Rechner bekommen eine Änderung erst, wenn
`version` in `.claude-plugin/plugin.json` steigt.
