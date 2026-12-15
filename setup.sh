#!/usr/bin/env bash
# One-time setup on Mac/Linux: installs everything and schedules run_daily.py at 07:00 every day.
set -e
cd "$(dirname "$0")"
python3 -m venv .venv
./.venv/bin/pip install -q --upgrade pip
./.venv/bin/pip install -q -r requirements.txt
./.venv/bin/python -m playwright install chromium
[ -f .env ] || cp .env.example .env
LINE="0 7 * * * cd \"$PWD\" && ./.venv/bin/python run_daily.py >> scrape.log 2>&1"
( crontab -l 2>/dev/null | grep -v "run_daily.py" ; echo "$LINE" ) | crontab -
echo "Done. Daily run scheduled at 07:00 (see: crontab -l). Logs go to scrape.log"
echo "Test now with: ./.venv/bin/python run_daily.py"
