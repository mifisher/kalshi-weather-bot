"""Truthful daily report from reconciled exchange records."""

from pathlib import Path

from .journal import Journal


def _dollars(microcents: int) -> str:
    return f"${microcents / 1_000_000:.2f}"


def daily_report(journal: Journal, date_utc: str) -> str:
    snapshots = journal.portfolio_snapshots_for_day(date_utc + "T00:00:00+00:00")
    submitted = journal.submitted_orders_for_day(date_utc + "T00:00:00+00:00")
    settlements = journal.settlements_for_day(date_utc + "T00:00:00+00:00")
    lines = [f"# Kalshi Bot Daily Report — {date_utc}", ""]

    if snapshots:
        snapshot = snapshots[-1]
        lines += [
            f"Available cash: {_dollars(snapshot['available_balance_microcents'])}",
            "Conservative open-position value: "
            f"{_dollars(snapshot['conservative_position_value_microcents'])}",
            f"Open-order reserve: {_dollars(snapshot['open_order_reserve_microcents'])}",
            f"Account equity: {_dollars(snapshot['account_equity_microcents'])}",
        ]
    else:
        lines.append("No reconciliation snapshots today.")

    settled_pnl = sum(
        settlement["revenue_microcents"]
        - settlement["yes_total_cost_microcents"]
        - settlement["no_total_cost_microcents"]
        - settlement["fee_microcents"]
        for settlement in settlements
    )
    lines += ["", f"Settled net P&L: {_dollars(settled_pnl)}", "", f"## submitted orders ({len(submitted)})"]
    if submitted:
        for order in submitted:
            lines.append(
                f"- submitted {order['action']} {order['side']} {order['ticker']} "
                f"({order['status']})"
            )
    else:
        lines.append("- (no submitted orders today)")

    for flag in ("permanent_halt", "halt_until"):
        value = journal.get_flag(flag)
        if value:
            lines += ["", f"**⚠️ {flag}:** {value}"]
    return "\n".join(lines) + "\n"


def write_report(home: Path, date_utc: str, text: str) -> Path:
    reports = home / "reports"
    reports.mkdir(exist_ok=True)
    path = reports / f"{date_utc}.md"
    path.write_text(text)
    return path
