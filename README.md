<div align="center">
  <img src="assets/kraveil-ui.png" alt="Kraveil web UI" width="900" />

  <h1>Kraveil</h1>
  <p><strong>A Linux desktop AI assistant — voice, text, web UI and a phone app</strong></p>
</div>

Kraveil controls the desktop it runs on (Hyprland, niri, Sway, X11): windows and workspaces, apps,
files, settings, media, schedules and routines — through text, live voice, a web UI, and the
Kraveil Connect Android app. Every state-changing action goes through a safety layer that asks
before anything destructive.

## Getting started

```bash
./install-linux.sh        # venv, native tool check, the `kraveil` command
kraveil start             # web UI + phone channel on https://<lan-ip>:8787
kraveil pair              # pair the phone app (QR in the terminal)
kraveil status | stop | restart | open | logs
```

Other entry points: `.venv/bin/python -m kraveil` (REPL), `kraveil ask "…"`, `kraveil voice test`,
`kraveil doctor`. Details: [README-LINUX.md](README-LINUX.md).

## Layout

| Path | What |
|---|---|
| `kraveil/` | The assistant (agent loop, skills, safety, platform backends, server). |
| `web/` | The web UI (Next.js), built into `kraveil/web-dist/`. |
| `android/` | Kraveil Connect, the phone app (Kotlin/Compose). |

## Tests

```bash
.venv/bin/python -m pytest tests -q
```
