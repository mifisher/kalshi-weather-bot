"""One-glance operational status: is the bot alive, collecting, and sane?

Rendered daily by cron into reports/status.md and read by the weekly
check-in. Everything comes from the journal (exchange-reconciled truth)
plus a scan of the cron log for stack traces.
"""

import re
from datetime import datetime, timedelta
from pathlib import Path

from .journal import Journal

STALE_AFTER_HOURS = 6  # cron runs every 4h during the day; >6h means missed runs
RECENT_ERROR_WINDOW_HOURS = 24  # older errors are history, not something actionable today

# logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s") produces
# "YYYY-MM-DD HH:MM:SS,mmm ERROR ...". Anchoring to line start (after strip)
# is deliberate: a rendered "  - `...`" bullet from a PAST status.md render —
# which this file appends to cron.log via cron's `>>` redirect — never starts
# with the bare timestamp, so this never re-matches its own prior output.
# Without this anchor, each day's error section would get quoted inside the
# next day's, nesting forever.
_ERROR_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2}) \d{2}:\d{2}:\d{2},\d+\s+(ERROR|CRITICAL)\b")


def _cron_log_errors(cron_log: Path | None, now: datetime,
                     max_lines: int = 5) -> list[str]:
    if not cron_log or not cron_log.exists():
        return []
    cutoff = now - timedelta(hours=RECENT_ERROR_WINDOW_HOURS)
    hits = []
    for raw_line in cron_log.read_text().splitlines():
        line = raw_line.strip()
        match = _ERROR_LINE.match(line)
        if match is None:
            continue
        if datetime.fromisoformat(match.group(1)) < cutoff.replace(tzinfo=None):
            continue
        hits.append(line)
    return hits[-max_lines:]


def status_summary(journal: Journal, mode: str, now: datetime,
                   cron_log: Path | None = None) -> str:
    lines = [f"# Kalshi Bot Status — {now.isoformat(timespec='seconds')}", ""]
    healthy = True

    lines.append(f"**Mode:** {mode}")

    last = journal.conn.execute(
        "SELECT ts, run_id, summary FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    if last:
        age_h = (now - datetime.fromisoformat(last["ts"])).total_seconds() / 3600
        stale = age_h > STALE_AFTER_HOURS
        healthy &= not stale
        flag = " ⚠️ STALE" if stale else ""
        lines.append(f"**Last run:** {last['ts']} ({age_h:.1f}h ago){flag} — {last['summary']}")
    else:
        healthy = False
        lines.append("**Last run:** never ⚠️")

    day_ago = (now - timedelta(hours=24)).isoformat()
    runs_24h = journal.conn.execute(
        "SELECT COUNT(*) FROM runs WHERE ts >= ?", (day_ago,)).fetchone()[0]
    bad_24h = journal.conn.execute(
        "SELECT COUNT(*) FROM runs WHERE ts >= ? AND (run_id = 'error' OR summary LIKE 'halted%')",
        (day_ago,)).fetchone()[0]
    healthy &= bad_24h == 0
    lines.append(f"**Runs last 24h:** {runs_24h} ({bad_24h} halted/error)")

    total, resolved = journal.conn.execute(
        "SELECT COUNT(*), COUNT(final_yes_outcome) FROM weather_observations").fetchone()
    lines.append(f"**Observations:** {total} collected, {resolved} resolved")
    per_station = journal.conn.execute(
        "SELECT station, COUNT(*) AS n, COUNT(final_yes_outcome) AS r"
        " FROM weather_observations GROUP BY station ORDER BY station").fetchall()
    for row in per_station:
        lines.append(f"  - {row['station']}: {row['n']} ({row['r']} resolved)")

    snap = journal.conn.execute(
        "SELECT ts, account_equity_microcents FROM portfolio_snapshots"
        " ORDER BY id DESC LIMIT 1").fetchone()
    if snap:
        lines.append(f"**Demo equity:** ${snap['account_equity_microcents'] / 1_000_000:.2f}"
                     f" (as of {snap['ts']})")

    orders = journal.conn.execute("SELECT COUNT(*) FROM exchange_orders").fetchone()[0]
    lines.append(f"**Exchange orders on record:** {orders}")

    for flag_name in ("permanent_halt", "halt_until"):
        value = journal.get_flag(flag_name)
        if value:
            healthy = False
            lines.append(f"**⚠️ {flag_name}:** {value}")

    log_errors = _cron_log_errors(cron_log, now)
    if log_errors:
        healthy = False
        lines.append("")
        lines.append("**Recent cron log errors:**")
        lines.extend(f"  - `{err}`" for err in log_errors)

    lines.insert(2, f"**Health:** {'✅ OK' if healthy else '⚠️ NEEDS ATTENTION'}")
    return "\n".join(lines) + "\n"
