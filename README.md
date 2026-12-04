# clarity-exporter

Exports everything the Microsoft Clarity Data Export API offers, per project, to JSON and one growing CSV. Python 3.9+, stdlib only.

## API limits (set by Clarity, not this script)
- One API token per project; no endpoint lists a workspace's projects.
- Only the last 1-3 days; no historical endpoint. Run it **daily** to build history.
- 10 requests per project per day, max 1,000 rows per response, no paging.

The script spends exactly the 10 daily calls: one with no dimension, then each of URL, Device, Country/Region, Browser, OS, Source, Medium, Campaign, Channel. Every response carries all metrics (traffic, dead/rage/quickback/error clicks, scroll depth, engagement time, popular pages, ...).

`--days auto` (default) sizes the window from the previous run: 3 days the first time, 1 day for daily runs, backfilling gaps up to 3.

## Tokens
Clarity -> Settings -> Data Export -> Generate new API token (project admin only).

    cp .env.example .env     # CLARITY_API_TOKEN=... or CLARITY_TOKEN_<NAME>=... (one per project)

## Run
    python3 clarity_export.py --check     # lists projects, spends no quota
    python3 clarity_export.py             # export all; --project NAME for one

Docker:

    docker compose run --rm clarity-export
    docker compose run --rm clarity-export --check

Output in `./data/<project>/`: `insights.csv` (every datapoint of every run, appended), `runs/<UTC time>/<dimension>.json` (raw responses) and `meta.json`, `state.json` (last success and a local per-day request counter). Exit code 3 means at least one call failed.

Tested against a local mock server only (`tests/mock_clarity.py`, port 8899, set `CLARITY_BASE_URL=http://127.0.0.1:8899/x`).
