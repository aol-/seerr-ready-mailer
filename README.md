# Seerr Ready Mailer (`v1.3.0`)

Zero-dependency Python 3 systemd daemon that watches **Seerr** media requests in read-only SQLite, verifies live playability directly against the **Plex Media Server** API, and emails requesters with a clean plain-text + HTML **"Ready on Plex"** notification (including TMDB poster art, summary, and a universal `app.plex.tv` deep link) the moment their movie or TV show lands on Plex.

## Features

- **Live Plex Verification:** Confirms movies actually have indexed, playable `Media` streams (`GET /library/metadata/{ratingKey}`) and TV seasons have indexed episodes (`leafCount >= 1` via `/children`) before emailing—preventing premature alerts while Plex is still scanning.
- **Zero Historical Spam (Auto-Seed):** On first run (or explicit `seed`), records all currently available historical requests and seasons into `ready_state.json` with `0` emails sent while leaving active in-flight downloads queued to notify as soon as they finish.
- **Smart Multi-Season TV Coalescing (`--settle-seconds 600`):** Sends immediately when 100% of requested seasons complete (`status = 5`), or waits for a quiet settle window on partial/unpacking multi-season packs and airing seasons so users receive one consolidated email instead of per-season spam.
- **Discord Sent-Email Reporting & Persistent 429/5xx Retry Queue:** Automatically posts a rich embed report (with title, TMDB poster art, season(s), recipient, sender address, request ID, and Plex deep link) into your Discord channel (`DISCORD_BOT_TOKEN` + `DISCORD_CHANNEL_ID` or `DISCORD_WEBHOOK_URL`) every time a user email is sent (opt out with `--no-discord-report`). Transient `429`/`5xx` and network errors retry with exponential backoff (honoring `Retry-After`) and enqueue into a bounded persistent `discord_retry_queue` drained automatically on subsequent poll cycles.
- **Hardened HTML, Email Header & Discord Escaping:** Sanitizes CR/LF header injections, restricts email & embed links/thumbnails strictly to `http://`/`https://` (blocking `javascript:`/`data:` URLs), escapes Discord Markdown metacharacters, neutralizes `@everyone`/`@here`/mention pings, and sends `allowed_mentions: {"parse": []}`.
- **Atomic Lockfile & Durable State Persistence:** Protects `ready_state.json` and retry-queue mutations across concurrent runs with an exclusive `fcntl.flock` lockfile (`--lock-file`), `fsync()` + `os.replace()` atomic writes, and automatic `.corrupt.<ts>` backup on unreadable state JSON.
- **Custom Sender Alias Verification (`verify-from` & Watchdog):** Enforces explicit RFC 5321 envelope `MAIL FROM`, `From`, and `Reply-To` headers (`SMTP_FROM` / `--smtp-from` / `SMTP_REPLY_TO`). When `SMTP_FROM` differs from `SMTP_USER` (e.g., sending from a Google Workspace alias via `smtp.gmail.com`), `verify-from` runs a self-cleaning IMAP loopback probe to detect if Gmail is still rewriting `From:` until added under **Settings → Accounts → Send mail as**, with optional once-daily Discord reminders and an automatic confirmation alert once cleared.
- **Universal Plex Deep Links:** Builds `https://app.plex.tv/desktop/#!/server/{machineId}/details?key=...` links that work for both LAN and remote users, linking directly to the movie, the newly available season, or the show.
- **Owner / User Exclusions (`--skip-users`):** Skip sending emails to server owners or specific accounts by Plex username, username, or email.
- **Safe & Zero Dependencies:** Uses only the Python 3 standard library, strictly read-only SQLite (`mode=ro`), and graceful `SIGTERM`/`SIGINT` shutdown.

## Quick Start

```bash
# 1. Copy .env.example to smtp.env and fill in SMTP credentials
cp .env.example smtp.env
chmod 600 smtp.env

# 2. Verify SMTP connectivity (and custom From alias preservation if SMTP_FROM != SMTP_USER)
set -a && . ./smtp.env && set +a
./seerr-ready-mailer smtp-check
./seerr-ready-mailer verify-from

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
- `status` — Show `ready_state.json` summary, outbound `From` alias status, and requests awaiting Plex availability.
- `smtp-check` — Verify SMTP TLS/SSL handshake and login (`NOOP`) without sending mail.
- `verify-from` — Send a self-cleaning loopback probe to verify that the SMTP relay preserves `SMTP_FROM` without rewriting it to `SMTP_USER`.
- `test-email <to_email>` — Send a sample "Ready on Plex" HTML + plain-text email to `<to_email>`.

## Testing

```bash
python3 -m unittest discover -v
```

## License

GPL-3.0-or-later (see `LICENSE`).
