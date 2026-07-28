"""Read-only connectivity check for the Kalshi demo portfolio."""

import sys

from kalshi_bot.config import Settings
from kalshi_bot.journal import Journal
from kalshi_bot.kalshi_client import KalshiClient
from kalshi_bot.reconcile import reconcile


def main() -> int:
    try:
        settings = Settings.load()
    except RuntimeError as error:
        print(f"Skipping smoke test — {error}")
        return 0
    if settings.env != "demo":
        print("Refusing: smoke test only runs against the Kalshi demo endpoint.")
        return 1

    client = KalshiClient(
        settings.base_url, settings.prefix, settings.key_id, settings.private_key_pem()
    )
    state = client.get_portfolio_state()
    snapshot = reconcile(client, Journal(settings.db_path))
    print(f"Demo endpoint: {settings.base_url}")
    print(f"Available cash: ${snapshot.available_balance_microcents / 1_000_000:.2f}")
    print("Conservative marks: "
          f"${snapshot.conservative_position_value_microcents / 1_000_000:.2f}")
    print(f"Current positions: {len(state.positions)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
