import datetime as dt
import importlib.machinery
import importlib.util
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SCRIPT_PATH = str(Path(__file__).resolve().parent / "seerr-ready-mailer")
_loader = importlib.machinery.SourceFileLoader("seerr_ready_mailer", _SCRIPT_PATH)
_spec = importlib.util.spec_from_loader("seerr_ready_mailer", _loader)
assert _spec is not None
srm = importlib.util.module_from_spec(_spec)
_loader.exec_module(srm)


def _init_seerr_db(db_path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(db_path))
    con.executescript(
        """
        CREATE TABLE user (
            id INTEGER PRIMARY KEY,
            email TEXT,
            username TEXT,
            plexUsername TEXT,
            plexToken TEXT
        );
        CREATE TABLE media (
            id INTEGER PRIMARY KEY,
            mediaType TEXT,
            tmdbId INTEGER,
            status INTEGER,
            status4k INTEGER,
            ratingKey TEXT,
            ratingKey4k TEXT
        );
        CREATE TABLE media_request (
            id INTEGER PRIMARY KEY,
            type TEXT,
            status INTEGER,
            is4k INTEGER DEFAULT 0,
            createdAt TEXT,
            mediaId INTEGER,
            requestedById INTEGER
        );
        CREATE TABLE season (
            id INTEGER PRIMARY KEY,
            mediaId INTEGER,
            seasonNumber INTEGER,
            status INTEGER,
            status4k INTEGER DEFAULT 1
        );
        CREATE TABLE season_request (
            id INTEGER PRIMARY KEY,
            requestId INTEGER,
            seasonNumber INTEGER,
            status INTEGER
        );
        """
    )
    con.execute("INSERT INTO user VALUES (1, 'owner@example.com', 'owner', 'owner', 'plex-tok-1')")
    con.execute("INSERT INTO user VALUES (2, 'alice@example.com', 'alice', 'alice_plex', NULL)")
    con.commit()
    return con


class SeerrReadyMailerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.seerr_dir = self.root / "seerr"
        (self.seerr_dir / "db").mkdir(parents=True)
        self.settings_path = self.seerr_dir / "settings.json"
        self.settings_path.write_text(
            json.dumps(
                {
                    "main": {"apiKey": "seerr-key-123"},
                    "plex": {"machineId": "machine-abc123", "ip": "plex", "port": 32400},
                }
            ),
            encoding="utf-8",
        )
        self.db_path = self.seerr_dir / "db" / "db.sqlite3"
        self.con = _init_seerr_db(self.db_path)
        self.data_dir = self.root / "data"
        self.data_dir.mkdir()

        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "SMTP_HOST": "smtp.example.com",
                "SMTP_PORT": "587",
                "SMTP_TLS": "1",
                "SMTP_USER": "notify@example.com",
                "SMTP_PASS": "secret",
                "SMTP_FROM": "notify@example.com",
                "SMTP_SENDER_NAME": '"Plex Media Server"',
            },
            clear=False,
        )
        self.env_patch.start()

    def tearDown(self) -> None:
        self.con.close()
        self.env_patch.stop()
        self.tmp.cleanup()

    def _make_args(self, skip_users: str = "owner", settle_seconds: int = 600):
        return srm.build_parser().parse_args(
            [
                "--seerr-config",
                str(self.settings_path),
                "--seerr-db",
                str(self.db_path),
                "--data-dir",
                str(self.data_dir),
                "--skip-users",
                skip_users,
                "--settle-seconds",
                str(settle_seconds),
                "once",
            ]
        )

    def test_season_labels_and_watch_url_and_email(self) -> None:
        self.assertEqual(srm.format_season_label([1]), "Season 1")
        self.assertEqual(srm.format_season_label([1, 2, 3]), "Seasons 1\u20133")
        self.assertEqual(srm.format_season_label([1, 3, 5]), "Seasons 1, 3, 5")

        url = srm.build_plex_watch_url("mach123", "98765")
        self.assertEqual(
            url,
            "https://app.plex.tv/desktop/#!/server/mach123/details?key=%2Flibrary%2Fmetadata%2F98765",
        )

        smtp_cfg = srm.resolve_smtp_config(self._make_args(), {})
        assert smtp_cfg is not None
        self.assertEqual(smtp_cfg["sender_name"], "Plex Media Server")
        msg = srm.build_ready_email(
            smtp_cfg,
            to_addr="alice@example.com",
            requester_name="alice_plex",
            media_type="tv",
            title="Severance",
            year="2022",
            overview="Mark leads a team of office workers.",
            poster_url="https://image.tmdb.org/t/p/w300/abc.jpg",
            watch_url=url,
            seasons=[1, 2],
        )
        self.assertEqual(msg["Subject"], "Ready on Plex: Severance (2022) \u2014 Seasons 1\u20132")
        self.assertEqual(msg["To"], "alice@example.com")
        self.assertIn("Plex Media Server", msg["From"])
        plain = msg.get_body(preferencelist=("plain",)).get_content()
        html_part = msg.get_body(preferencelist=("html",)).get_content()
        self.assertIn(url, plain)
        self.assertIn("Watch on Plex", html_part)
        self.assertIn("https://image.tmdb.org/t/p/w300/abc.jpg", html_part)

    def test_auto_seed_and_new_movie_plex_verification(self) -> None:
        # Historical completed movie (req 1) + in-flight movie (req 2) + orphan NULL season_request row
        self.con.execute("INSERT INTO season_request VALUES (999, NULL, 1, 5)")
        self.con.execute("INSERT INTO season VALUES (999, NULL, 1, 5, 1)")
        self.con.execute("INSERT INTO media VALUES (10, 'movie', 100, 5, 1, 'rk-old', NULL)")
        self.con.execute("INSERT INTO media_request VALUES (1, 'movie', 5, 0, '2026-01-01', 10, 2)")
        self.con.execute("INSERT INTO media VALUES (12, 'movie', 101, 7, 1, NULL, NULL)")
        self.con.execute("INSERT INTO media_request VALUES (3, 'movie', 5, 0, '2026-01-02', 12, 2)")
        self.con.execute("INSERT INTO media VALUES (11, 'movie', 200, 3, 1, NULL, NULL)")
        self.con.execute("INSERT INTO media_request VALUES (2, 'movie', 2, 0, '2026-12-21', 11, 2)")
        self.con.commit()

        args = self._make_args()
        sent: list = []

        with mock.patch.object(srm, "send_smtp_message", side_effect=lambda _cfg, m: sent.append(m)):
            # First run auto-seeds req 1 & deleted-historical req 3, and does not touch in-flight req 2
            self.assertTrue(srm._ensure_baseline_seed(args))
            self.assertEqual(len(sent), 0)

            state = json.loads((self.data_dir / "ready_state.json").read_text(encoding="utf-8"))
            self.assertIn("1", state["requests"])
            self.assertIn("3", state["requests"])
            self.assertNotIn("2", state["requests"])

            # Req 2 gets ratingKey in Seerr, but Plex has NOT indexed playable Media yet
            self.con.execute("UPDATE media SET status=5, ratingKey='rk-new' WHERE id=11")
            self.con.execute("UPDATE media_request SET status=5 WHERE id=2")
            self.con.commit()

            with mock.patch.object(srm, "verify_plex_movie", return_value=None):
                counts = srm.process_poll_cycle(args)
                self.assertEqual(counts["emailed"], 0)
                self.assertEqual(len(sent), 0)

            # Now Plex reports playable Media -> email fires once!
            with (
                mock.patch.object(
                    srm,
                    "verify_plex_movie",
                    return_value={"rating_key": "rk-new", "title": "Dune", "year": "2021", "summary": "Arrakis"},
                ),
                mock.patch.object(
                    srm,
                    "fetch_seerr_metadata",
                    return_value={
                        "title": "Dune",
                        "year": "2021",
                        "overview": "A mythic journey.",
                        "poster_url": "https://image.tmdb.org/t/p/w300/dune.jpg",
                    },
                ),
            ):
                counts = srm.process_poll_cycle(args)
                self.assertEqual(counts["emailed"], 1)
                self.assertEqual(len(sent), 1)
                self.assertEqual(sent[0]["To"], "alice@example.com")
                self.assertIn("Dune (2021)", sent[0]["Subject"])

                # Next cycle must NOT re-send
                counts2 = srm.process_poll_cycle(args)
                self.assertEqual(counts2["emailed"], 0)
                self.assertEqual(len(sent), 1)

    def test_skip_owner_user(self) -> None:
        (self.data_dir / "ready_state.json").write_text(json.dumps({"requests": {}}), encoding="utf-8")
        self.con.execute("INSERT INTO media VALUES (20, 'movie', 300, 5, 1, 'rk-owner', NULL)")
        self.con.execute("INSERT INTO media_request VALUES (5, 'movie', 5, 0, '2026-12-21', 20, 1)")
        self.con.commit()

        args = self._make_args(skip_users="owner")
        sent: list = []
        with (
            mock.patch.object(
                srm,
                "verify_plex_movie",
                return_value={"rating_key": "rk-owner", "title": "Owner Film", "year": "2026", "summary": ""},
            ),
            mock.patch.object(srm, "send_smtp_message", side_effect=lambda _cfg, m: sent.append(m)),
        ):
            counts = srm.process_poll_cycle(args)
            self.assertEqual(counts["emailed"], 0)
            self.assertEqual(counts["skipped"], 1)
            self.assertEqual(len(sent), 0)

    def test_tv_multiseason_coalescing_and_settle_window(self) -> None:
        (self.data_dir / "ready_state.json").write_text(json.dumps({"requests": {}}), encoding="utf-8")
        self.con.execute("INSERT INTO media VALUES (30, 'tv', 400, 4, 1, 'rk-show', NULL)")
        self.con.execute("INSERT INTO media_request VALUES (9, 'tv', 2, 0, '2026-12-21', 30, 2)")
        self.con.execute("INSERT INTO season VALUES (1, 30, 1, 5, 1)")
        self.con.execute("INSERT INTO season VALUES (2, 30, 2, 4, 1)")
        self.con.execute("INSERT INTO season VALUES (3, 30, 3, 3, 1)")
        self.con.execute("INSERT INTO season_request VALUES (1, 9, 1, 5)")
        self.con.execute("INSERT INTO season_request VALUES (2, 9, 2, 2)")
        self.con.execute("INSERT INTO season_request VALUES (3, 9, 3, 2)")
        self.con.commit()

        args = self._make_args(settle_seconds=600)
        sent: list = []
        t0 = dt.datetime(2026, 12, 21, 12, 0, 0, tzinfo=dt.timezone.utc)

        plex_partial_1 = {
            "show_rating_key": "rk-show",
            "title": "Andor",
            "year": "2022",
            "summary": "Rebellion",
            "seasons": {
                1: {"leaf_count": 12, "rating_key": "rk-s1"},
                2: {"leaf_count": 0, "rating_key": "rk-s2"},
            },
        }
        plex_partial_2 = {
            "show_rating_key": "rk-show",
            "title": "Andor",
            "year": "2022",
            "summary": "Rebellion",
            "seasons": {
                1: {"leaf_count": 12, "rating_key": "rk-s1"},
                2: {"leaf_count": 6, "rating_key": "rk-s2"},
            },
        }
        meta = {"title": "Andor", "year": "2022", "overview": "Rebellion", "poster_url": ""}

        with (
            mock.patch.object(srm, "fetch_seerr_metadata", return_value=meta),
            mock.patch.object(srm, "send_smtp_message", side_effect=lambda _cfg, m: sent.append(m)),
        ):
            # t0: only S1 playable while S2/S3 still pending -> enters settling window (no email yet)
            with mock.patch.object(srm, "verify_plex_tv_seasons", return_value=plex_partial_1):
                c1 = srm.process_poll_cycle(args, now_dt=t0)
                self.assertEqual(c1["settling"], 1)
                self.assertEqual(c1["emailed"], 0)

            # t0 + 3 min: S2 arrives -> signature changes, timer resets (still no spam)
            with mock.patch.object(srm, "verify_plex_tv_seasons", return_value=plex_partial_2):
                c2 = srm.process_poll_cycle(args, now_dt=t0 + dt.timedelta(minutes=3))
                self.assertEqual(c2["settling"], 1)
                self.assertEqual(c2["emailed"], 0)

                # t0 + 14 min (11 min quiet since S2 landed): ONE consolidated email for Seasons 1-2
                c3 = srm.process_poll_cycle(args, now_dt=t0 + dt.timedelta(minutes=14))
                self.assertEqual(c3["emailed"], 1)
                self.assertEqual(len(sent), 1)
                self.assertIn("Seasons 1\u20132", sent[0]["Subject"])

            # Later, S3 completes (status=5, all remaining complete!) -> emailed immediately with season deep link!
            self.con.execute("UPDATE season SET status=5 WHERE id=3")
            self.con.execute("UPDATE season_request SET status=5 WHERE id=3")
            self.con.commit()
            plex_s3 = {
                "show_rating_key": "rk-show",
                "title": "Andor",
                "year": "2022",
                "summary": "Rebellion",
                "seasons": {
                    1: {"leaf_count": 12, "rating_key": "rk-s1"},
                    2: {"leaf_count": 6, "rating_key": "rk-s2"},
                    3: {"leaf_count": 10, "rating_key": "rk-s3"},
                },
            }
            with mock.patch.object(srm, "verify_plex_tv_seasons", return_value=plex_s3):
                c4 = srm.process_poll_cycle(args, now_dt=t0 + dt.timedelta(hours=2))
                self.assertEqual(c4["emailed"], 1)
                self.assertEqual(len(sent), 2)
                self.assertIn("Season 3", sent[1]["Subject"])
                plain = sent[1].get_body(preferencelist=("plain",)).get_content()
                self.assertIn("rk-s3", plain)

    def test_explicit_envelope_from_and_reply_to(self) -> None:
        smtp_cfg = {
            "host": "smtp.gmail.com",
            "port": 587,
            "tls": True,
            "ssl": False,
            "user": "owner@example.com",
            "pass": "secret",
            "from": "media@example.com",
            "reply_to": "media@example.com",
            "sender_name": "Plex Media Server",
            "imap_host": "imap.gmail.com",
            "imap_port": 993,
        }
        msg = srm.build_ready_email(
            smtp_cfg,
            to_addr="alice@example.com",
            requester_name="alice",
            media_type="movie",
            title="Arrival",
            year="2016",
            overview="First contact.",
            poster_url="",
            watch_url="https://app.plex.tv/desktop",
        )
        self.assertEqual(msg["From"], "Plex Media Server <media@example.com>")
        self.assertEqual(msg["Reply-To"], "Plex Media Server <media@example.com>")

        fake_smtp = mock.MagicMock()
        fake_smtp.__enter__.return_value = fake_smtp
        with mock.patch.object(srm, "_open_smtp", return_value=fake_smtp):
            srm.send_smtp_message(smtp_cfg, msg)
        fake_smtp.send_message.assert_called_once_with(msg, from_addr="media@example.com")

    def test_from_alias_watchdog_reminder_and_clearance(self) -> None:
        state_path = self.data_dir / "ready_state.json"
        state = {"requests": {}}
        args = self._make_args()
        smtp_cfg = {
            "host": "smtp.gmail.com",
            "port": 587,
            "tls": True,
            "ssl": False,
            "user": "owner@example.com",
            "pass": "secret",
            "from": "media@example.com",
            "reply_to": "media@example.com",
            "sender_name": "Plex Media Server",
            "imap_host": "imap.gmail.com",
            "imap_port": 993,
        }
        t0 = dt.datetime(2026, 12, 24, 12, 0, 0, tzinfo=dt.timezone.utc)
        alerts: list[tuple[str, str, int]] = []

        def _capture_alert(_args, title, desc, color=0):
            alerts.append((title, desc, color))
            return True

        with mock.patch.object(srm, "send_discord_alert", side_effect=_capture_alert):
            # Startup init arms reminder for 24h later without immediate Discord ping
            srm.check_from_alias_watchdog(args, smtp_cfg, state, state_path, init_only=True, now_dt=t0)
            self.assertEqual(len(alerts), 0)

            # Before 24h: does not probe or remind
            with mock.patch.object(srm, "probe_from_alias_loopback") as m_probe:
                srm.check_from_alias_watchdog(
                    args, smtp_cfg, state, state_path, now_dt=t0 + dt.timedelta(hours=12)
                )
                m_probe.assert_not_called()

            # At +25h, still rewritten & not in_progress -> sends 1 daily reminder
            with (
                mock.patch.object(srm, "probe_from_alias_loopback", return_value=(False, "owner@example.com")),
                mock.patch.object(srm, "inspect_latest_sent_from", return_value=("owner@example.com", False)),
            ):
                srm.check_from_alias_watchdog(
                    args, smtp_cfg, state, state_path, now_dt=t0 + dt.timedelta(hours=25)
                )
                self.assertEqual(len(alerts), 1)
                self.assertIn("Manual Action Needed", alerts[0][0])

            # At +50h, Gmail confirmation email detected (in_progress=True) -> reminder suppressed
            with (
                mock.patch.object(srm, "probe_from_alias_loopback", return_value=(False, "owner@example.com")),
                mock.patch.object(srm, "inspect_latest_sent_from", return_value=("owner@example.com", True)),
            ):
                srm.check_from_alias_watchdog(
                    args, smtp_cfg, state, state_path, now_dt=t0 + dt.timedelta(hours=50)
                )
                self.assertEqual(len(alerts), 1)

            # At +75h, alias preserved -> marks verified & posts one-time confirmation
            with mock.patch.object(srm, "probe_from_alias_loopback", return_value=(True, "media@example.com")):
                srm.check_from_alias_watchdog(
                    args, smtp_cfg, state, state_path, now_dt=t0 + dt.timedelta(hours=75)
                )
                self.assertEqual(state.get("from_alias_verified"), "media@example.com")
                self.assertEqual(len(alerts), 2)
                self.assertIn("Verified", alerts[1][0])

            # At +120h, already verified -> never probes again
            with mock.patch.object(srm, "probe_from_alias_loopback") as m_probe2:
                srm.check_from_alias_watchdog(
                    args, smtp_cfg, state, state_path, now_dt=t0 + dt.timedelta(hours=120)
                )
                m_probe2.assert_not_called()

    def test_discord_report_on_sent_movie_and_tv_and_failure_isolation(self) -> None:
        (self.data_dir / "ready_state.json").write_text(json.dumps({"requests": {}}), encoding="utf-8")
        # Movie req #100 and TV req #101 (single completed season)
        self.con.execute("INSERT INTO media VALUES (100, 'movie', 501, 5, 1, 'rk-mv-100', NULL)")
        self.con.execute("INSERT INTO media_request VALUES (100, 'movie', 5, 0, '2026-12-25', 100, 2)")
        self.con.execute("INSERT INTO media VALUES (101, 'tv', 502, 5, 1, 'rk-tv-101', NULL)")
        self.con.execute("INSERT INTO media_request VALUES (101, 'tv', 5, 0, '2026-12-25', 101, 2)")
        self.con.execute("INSERT INTO season VALUES (101, 101, 1, 5, 1)")
        self.con.execute("INSERT INTO season_request VALUES (101, 101, 1, 5)")
        self.con.commit()

        args = self._make_args()
        discord_calls: list[dict] = []

        def _capture_discord(_args, title, description="", color=0, **kwargs):
            discord_calls.append({"title": title, "description": description, "color": color, **kwargs})
            return True

        with (
            mock.patch.object(
                srm,
                "verify_plex_movie",
                return_value={"rating_key": "rk-mv-100", "title": "Interstellar", "year": "2014", "summary": "Space"},
            ),
            mock.patch.object(
                srm,
                "verify_plex_tv_seasons",
                return_value={
                    "show_rating_key": "rk-tv-101",
                    "title": "Silo",
                    "year": "2023",
                    "summary": "Underground",
                    "seasons": {1: {"leaf_count": 10, "rating_key": "rk-s1-101"}},
                },
            ),
            mock.patch.object(
                srm,
                "fetch_seerr_metadata",
                side_effect=lambda _u, _k, mtype, _tid, fallback=None: {
                    "title": fallback["title"],
                    "year": fallback["year"],
                    "overview": fallback["summary"],
                    "poster_url": f"https://image.tmdb.org/t/p/w300/{mtype}.jpg",
                },
            ),
            mock.patch.object(srm, "send_smtp_message"),
            mock.patch.object(srm, "send_discord_alert", side_effect=_capture_discord),
        ):
            counts = srm.process_poll_cycle(args)
            self.assertEqual(counts["emailed"], 2)
            self.assertEqual(len(discord_calls), 2)
            self.assertIn("Interstellar (2014)", discord_calls[0]["title"])
            self.assertEqual(discord_calls[0]["thumbnail_url"], "https://image.tmdb.org/t/p/w300/movie.jpg")
            self.assertIn("alice@example.com", discord_calls[0]["fields"][0]["value"])
            self.assertIn("notify@example.com", discord_calls[0]["fields"][1]["value"])

            self.assertIn("Silo (2023)", discord_calls[1]["title"])
            self.assertIn("Season 1", discord_calls[1]["title"])
            self.assertIn("rk-s1-101", discord_calls[1]["url"])

            log_lines = [
                json.loads(line)
                for line in (self.data_dir / "sent_log.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(len(log_lines), 2)
            self.assertTrue(all(rec.get("discord_reported") is True for rec in log_lines))

        # Test failure isolation: Discord exception must NOT cause a duplicate email on next poll
        self.con.execute("INSERT INTO media VALUES (102, 'movie', 503, 5, 1, 'rk-mv-102', NULL)")
        self.con.execute("INSERT INTO media_request VALUES (102, 'movie', 5, 0, '2026-12-25', 102, 2)")
        self.con.commit()
        sent_emails: list = []
        with (
            mock.patch.object(
                srm,
                "verify_plex_movie",
                return_value={"rating_key": "rk-mv-102", "title": "Contact", "year": "1997", "summary": "Signal"},
            ),
            mock.patch.object(
                srm,
                "fetch_seerr_metadata",
                return_value={"title": "Contact", "year": "1997", "overview": "Signal", "poster_url": ""},
            ),
            mock.patch.object(srm, "send_smtp_message", side_effect=lambda _c, m: sent_emails.append(m)),
            mock.patch.object(srm, "send_discord_alert", side_effect=RuntimeError("discord timeout")),
        ):
            c1 = srm.process_poll_cycle(args)
            self.assertEqual(c1["emailed"], 1)
            c2 = srm.process_poll_cycle(args)
            self.assertEqual(c2["emailed"], 0)
            self.assertEqual(len(sent_emails), 1)


if __name__ == "__main__":
    unittest.main()
