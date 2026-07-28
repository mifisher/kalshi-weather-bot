from kalshi_bot.domain import ExchangeOrder, ExchangeSettlement
from kalshi_bot.journal import Journal
from kalshi_bot.portfolio import CalculatedSnapshot
from kalshi_bot.report import daily_report, write_report


def seed_reconciled_journal(tmp_path) -> Journal:
    journal = Journal(tmp_path / "journal.db")
    journal.record_portfolio_snapshot(CalculatedSnapshot(
        available_balance_microcents=12_345_000,
        conservative_position_value_microcents=2_500_000,
        reported_position_value_microcents=2_700_000,
        open_order_reserve_microcents=500_000,
        account_equity_microcents=14_345_000,
    ))
    journal.upsert_exchange_order(ExchangeOrder(
        "order-1", "client-1", "KXHIGHCHI-26JUL12-T80", "yes", "buy", "bid", "resting",
        400_000, 600_000, 0, 100, 100, 0, 0, 0, 0,
        "2026-07-10T10:00:00+00:00", "2026-07-10T10:00:00+00:00",
    ))
    journal.upsert_settlement(ExchangeSettlement(
        "KXHIGHCHI-26JUL10-T80", "yes", 100, 400_000, 0, 0, 1_000_000,
        10_000, 1_000_000, "2026-07-10T16:00:00+00:00",
    ))
    journal.conn.execute(
        "UPDATE portfolio_snapshots SET ts = '2026-07-10T09:00:00+00:00'"
    )
    journal.conn.commit()
    return journal


def test_daily_report_separates_cash_marks_reserve_and_settled_pnl(tmp_path):
    report = daily_report(seed_reconciled_journal(tmp_path), "2026-07-10")

    assert "Available cash: $12.35" in report
    assert "Conservative open-position value: $2.50" in report
    assert "Open-order reserve: $0.50" in report
    assert "Settled net P&L: $0.59" in report
    assert "submitted" in report


def test_report_handles_empty_day(tmp_path):
    text = daily_report(Journal(tmp_path / "j.db"), "2026-07-07")
    assert "No reconciliation snapshots today" in text
    assert "(no submitted orders today)" in text


def test_write_report(tmp_path):
    path = write_report(tmp_path, "2026-07-07", "hello\n")
    assert path.read_text() == "hello\n"
    assert path.name == "2026-07-07.md"
