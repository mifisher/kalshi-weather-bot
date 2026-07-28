from datetime import datetime, timezone

from kalshi_bot.journal import Journal
from kalshi_bot.status import status_summary

NOW = datetime(2026, 7, 21, 22, 0, tzinfo=timezone.utc)


def seeded(tmp_path):
    j = Journal(tmp_path / "j.db")
    j.conn.execute(
        "INSERT INTO runs (ts, run_id, summary) VALUES (?, 'collector', 'candidates=18 submitted=0')",
        ("2026-07-21T21:01:19+00:00",))
    j.conn.execute(
        "INSERT INTO weather_observations (station, target_date, forecast_issued_at,"
        " forecast_high, model_probability, candidate_ticker, rule_text_hash,"
        " strike_description, final_yes_outcome)"
        " VALUES ('KNYC', '2026-07-20', '2026-07-19T21:00:00+00:00', 85, '0.4', 'T1', 'h', 'greater_than:83', 1)")
    j.conn.execute(
        "INSERT INTO weather_observations (station, target_date, forecast_issued_at,"
        " forecast_high, model_probability, candidate_ticker, rule_text_hash,"
        " strike_description, final_yes_outcome)"
        " VALUES ('KMDW', '2026-07-22', '2026-07-21T21:00:00+00:00', 90, '0.2', 'T2', 'h', 'greater_than:88', NULL)")
    j.conn.commit()
    return j


def test_healthy_status(tmp_path):
    text = status_summary(seeded(tmp_path), "collector", NOW)
    assert "✅ OK" in text
    assert "**Mode:** collector" in text
    assert "(1.0h ago)" in text
    assert "**Observations:** 2 collected, 1 resolved" in text
    assert "KNYC: 1 (1 resolved)" in text


def test_stale_run_flags_unhealthy(tmp_path):
    late = datetime(2026, 7, 22, 8, 0, tzinfo=timezone.utc)  # 11h after last run
    text = status_summary(seeded(tmp_path), "collector", late)
    assert "⚠️ STALE" in text and "NEEDS ATTENTION" in text


def test_no_runs_is_unhealthy(tmp_path):
    text = status_summary(Journal(tmp_path / "j.db"), "collector", NOW)
    assert "never ⚠️" in text and "NEEDS ATTENTION" in text


def test_halt_flag_surfaces(tmp_path):
    j = seeded(tmp_path)
    j.set_flag("permanent_halt", "drawdown breached")
    text = status_summary(j, "collector", NOW)
    assert "permanent_halt" in text and "NEEDS ATTENTION" in text


def test_cron_log_errors_surface(tmp_path):
    log = tmp_path / "cron.log"
    log.write_text(
        "ok line\n"
        "Traceback (most recent call last):\n"
        "  File \"scanner.py\", line 152\n"
        "requests.exceptions.HTTPError: 500 Server Error\n"
        "2026-07-21 21:00:00,123 ERROR weather market skipped: KXHIGHAUS-T90\n"
    )
    text = status_summary(seeded(tmp_path), "collector", NOW, cron_log=log)
    assert "Recent cron log errors" in text
    assert "ERROR weather market skipped" in text


def test_stale_cron_log_errors_are_not_shown(tmp_path):
    log = tmp_path / "cron.log"
    log.write_text("2026-07-01 09:00:00,000 ERROR ancient, already investigated\n")
    text = status_summary(seeded(tmp_path), "collector", NOW, cron_log=log)
    assert "Recent cron log errors" not in text


def test_own_prior_rendered_output_never_reappears_as_an_error(tmp_path):
    """Regression test: cron appends each day's --status stdout to the same
    cron.log it's later scanned for errors. A naive substring match on
    "ERROR"/"Traceback" would re-quote its own previous rendering forever,
    nesting one layer deeper every day. Simulate two days of that append
    cycle and confirm the nesting never starts."""
    log = tmp_path / "cron.log"
    log.write_text(
        "2026-07-21 21:00:00,123 ERROR weather market skipped: KXHIGHAUS-T90\n")
    journal = seeded(tmp_path)

    day1 = status_summary(journal, "collector", NOW, cron_log=log)
    with log.open("a") as f:
        f.write(day1)  # simulate cron's `--status >> cron.log`

    day2 = status_summary(journal, "collector", NOW, cron_log=log)

    assert day1.count("KXHIGHAUS-T90") == 1
    assert day2.count("KXHIGHAUS-T90") == 1  # not 2 — no re-quoting of day1's bullet
    assert "- `  - `" not in day2  # the literal nesting pattern from the old bug
