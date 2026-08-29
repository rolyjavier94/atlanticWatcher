# Hurricane Tracker Bot

This project fetches live National Hurricane Center data, generates a static dashboard in `index.html`, archives older snapshots in `hist/`, and can send Discord alerts for active storms or high-risk invests.

## What It Does

- Pulls active Atlantic storm data from the NHC `CurrentStorms.json` feed.
- Pulls Atlantic outlook and invest information from the NHC RSS and KMZ feeds.
- Writes the latest dashboard to `index.html`.
- Moves the previous `index.html` into `hist/` with a timestamped filename.
- Tracks alert cadence in `alert_state.json` so repeated Discord messages are rate-limited.

## Requirements

- Python 3.10 or newer
- Internet access to the NHC feeds
- Optional: a Discord webhook if you want alerts sent automatically

## Setup

1. Create and activate a virtual environment.
2. Install the dependency:

```powershell
pip install -r requirements.txt
```

## Manual Run

From the project folder, run:

```powershell
python main.py
```

After the script finishes, open `index.html` in a browser to view the latest dashboard.

## Optional Alert Configuration

The script can post alerts to Discord. Set these environment variables before running:

- `ALERT_ENV`
  - `prod` uses `DISCORD_WEBHOOK_URL`
  - `test` uses `DISCORD_TEST_WEBHOOK_URL`
  - `auto` prefers the test webhook if it is set, otherwise the production webhook
- `DISCORD_WEBHOOK_URL`
- `DISCORD_TEST_WEBHOOK_URL`
- `FORCE_ALERT_SEND`
  - Set to `1`, `true`, `yes`, or `on` to bypass alert cadence checks

Example PowerShell session:

```powershell
$env:ALERT_ENV = 'test'
$env:DISCORD_TEST_WEBHOOK_URL = 'https://discord.com/api/webhooks/...'
python main.py
```

## Output Files

- `index.html` - current dashboard
- `hist/` - archived dashboard snapshots
- `alert_state.json` - saved alert cadence state

## Tests

Run the unit tests with:

```powershell
python -m unittest discover -s tests
```

## Notes

- If active Atlantic storms exist, the dashboard focuses on storms first and skips the invest section.
- If no active storms are found, the dashboard lists invests from the latest NHC outlook feed.
- Coordinate data for invests comes from the NHC Atlantic KMZ feed.