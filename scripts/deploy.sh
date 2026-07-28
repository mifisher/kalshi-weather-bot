#!/usr/bin/env bash
# Deploy local main to the VPS: push -> pull -> sync deps -> test.
# Refuses to finish if the test suite fails on the server.
set -euo pipefail

# e.g. export KALSHI_BOT_VPS=user@your-host
VPS="${KALSHI_BOT_VPS:?set KALSHI_BOT_VPS to user@host}"

echo "==> pushing to GitHub"
git push origin main

echo "==> updating VPS"
ssh "$VPS" 'cd kalshi-bot \
  && git pull --ff-only \
  && ~/.local/bin/uv sync -q \
  && ~/.local/bin/uv run pytest -q'

echo "==> deployed. VPS is on:"
ssh "$VPS" 'cd kalshi-bot && git log --oneline -1'
