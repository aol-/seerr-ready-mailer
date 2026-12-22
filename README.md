# Seerr Ready Mailer (`v1.0.0`)

Zero-dependency Python 3 systemd daemon that watches **Seerr** media requests in read-only SQLite, verifies live playability directly against the **Plex Media Server** API, and emails requesters with a clean plain-text + HTML **"Ready on Plex"** notification (including TMDB poster art, summary, and a universal `app.plex.tv` deep link) the moment their movie or TV show lands on Plex.

## Features

- **Live Plex Verification:** Confirms movies actually have indexed, playable `Media` streams (`GET /library/metadata/{ratingKey}`) and TV seasons have indexed episodes (`leafCount >= 1` via `/children`) before emailing—preventing premature alerts while Plex is still scanning.
- **Zero Historical Spam (Auto-Seed):** On first run (or explicit `seed`), records all currently available historical requests and seasons into `ready_state.json` with `0` emails sent while leaving active in-flight downloads queued to notify as soon as they finish.
- **Smart Multi-Season TV Coalescing (`--settle-seconds 600`):** Sends immediately when 100% of requested seasons complete (`status = 5`), or waits for a quiet settle window on partial/unpacking multi-season packs and airing seasons so users receive one consolidated email instead of per-season spam.
- **Universal Plex Deep Links:** Builds `https://app.plex.tv/desktop/#!/server/{machineId}/details?key=...` links that work for both LAN and remote users, linking directly to the movie, the newly available season, or the show.
- **Owner / User Exclusions (`--skip-users`):** Skip sending emails to server owners or specific accounts by Plex username, username, or email.
- **Safe & Zero Dependencies:** Uses only the Python 3 standard library, strictly read-only SQLite (`mode=ro`), atomic state writes (`.tmp` + `replace()`), and graceful `SIGTERM`/`SIGINT` shutdown.

## Quick Start

```bash
# 1. Copy .env.example to smtp.env and fill in SMTP credentials
cp .env.example smtp.env
chmod 600 smtp.env

# 2. Verify SMTP connectivity without sending an email
set -a && . ./smtp.env && set +a
./seerr-ready-mailer smtp-check

# 3. Baseline-seed existing available requests (0 emails sent)
./seerr-ready-mailer --skip-users admin seed

# 4. Inspect current state & in-flight requests
./seerr-ready-mailer --skip-users admin status

# 5. Run continuously (or install systemd/seerr-ready-mailer.service)
./seerr-ready-mailer --skip-users admin --interval 30 --settle-seconds 600 daemon
```

## Subcommands

- `daemon` — Continuously poll Seerr + Plex every `--interval` seconds (auto-seeds on first boot).
- `once [--dry-run]` — Run a single poll cycle and exit.
- `seed` — Record all currently playable requests/seasons in `ready_state.json` without sending emails.
- `status` — Show seeded, emailed, skipped, settling, and awaiting-Plex request counts.
- `smtp-check` — Verify SMTP TLS/SSL handshake and login (`NOOP`) without sending mail.
- `test-email <to_email>` — Send a sample "Ready on Plex" HTML + plain-text email to `<to_email>`.

## Testing

```bash
python3 -m unittest discover -v
```

## License

GPL-3.0-or-later (see `LICENSE`).
