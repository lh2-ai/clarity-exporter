#!/usr/bin/env python3
"""Microsoft Clarity export: pull every metric x dimension the Data Export API offers.

Run (Python 3.9+, stdlib only):
    python3 clarity_export.py --check            # validate tokens, spend no quota
    python3 clarity_export.py                    # export every configured project
    python3 clarity_export.py --project shop     # one project

What the API is (https://learn.microsoft.com/en-us/clarity/clarity-data-export-api):
    GET https://www.clarity.ms/export-data/api/v1/project-live-insights
    Authorization: Bearer <project API token>   (Clarity -> Settings -> Data Export, admin only)
    numOfDays=1|2|3, optional dimension1..dimension3
Hard limits, none of which a script can get around:
    * one token == one project; there is no call that lists a workspace's projects
    * only the last 24/48/72 hours; there is no historical endpoint
    * 10 requests per project per day, 1,000 rows per response, no paging
    * responses are UTC

So "everything" means: one call with no dimension, then each of the nine dimensions on its
own = exactly 10 calls, the whole daily quota. Every response already carries all metrics
(Traffic, Dead/Rage/Quickback/Error click, Excessive scroll, Script error, Scroll depth,
Engagement time, Popular pages, ...). Run it once a day (cron / launchd) to build history:
with --days auto (default) the window is sized from the previous run, so daily runs do not
overlap (1 day) and a first run or a gap backfills up to 3 days.

Tokens, from DataLabs/.env or the environment (one project per token):
    CLARITY_API_TOKEN=<jwt>                    project named "default"
    CLARITY_TOKEN_<NAME>=<jwt>                 project <name>, e.g. CLARITY_TOKEN_SHOP
    --token name=<jwt>                         ad hoc (visible in ps; prefer .env)

Writes under outputs/clarity-export/<project>/ (or --out):
    runs/<UTC timestamp>/<dimension>.json     raw API response, one file per call
    runs/<UTC timestamp>/meta.json            window, calls made, errors
    insights.csv                              every datapoint of every run, appended; columns:
                                              fetched_at, window_days, dimension, metric, <fields>
    state.json                                last success + local per-day request counter
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

try:
    from datalabs_paths import ENV_FILE, load_env, outputs_for  # workspace invariants
except Exception:  # standalone copy
    ENV_FILE = Path(".env")
    outputs_for = lambda c, *p: Path("outputs", c, *p)  # noqa: E731

    def load_env(path=None):  # minimal fallback
        return {}

BASE_URL = "https://www.clarity.ms/export-data/api/v1/project-live-insights"
DAILY_QUOTA = 10
# Order matters: baseline first, so a quota failure still leaves the headline numbers.
DIMENSIONS: List[Optional[str]] = [
    None, "URL", "Device", "Country/Region", "Browser", "OS",
    "Source", "Medium", "Campaign", "Channel",
]
COMPONENT = "clarity-export"


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc):%H:%M:%S}] {msg}", flush=True)


# ── projects / tokens ────────────────────────────────────────────────────────

def discover_projects(cli_tokens: List[str]) -> Dict[str, str]:
    load_env()
    projects: Dict[str, str] = {}
    if os.environ.get("CLARITY_API_TOKEN"):
        projects["default"] = os.environ["CLARITY_API_TOKEN"].strip()
    for key, val in os.environ.items():
        if key.startswith("CLARITY_TOKEN_") and val.strip():
            projects[key[len("CLARITY_TOKEN_"):].lower()] = val.strip()
    for item in cli_tokens:
        name, sep, tok = item.partition("=")
        if not sep or not tok:
            sys.exit(f"--token must be name=<jwt>, got {item!r}")
        projects[name.strip().lower()] = tok.strip()
    return projects


# ── HTTP ─────────────────────────────────────────────────────────────────────

class QuotaExhausted(Exception):
    pass


def call(token: str, days: int, dimension: Optional[str], base: str, retries: int = 4):
    """One API call. Returns parsed JSON. 429 is final (daily quota); 5xx/network retry."""
    params = {"numOfDays": str(days)}
    if dimension:
        params["dimension1"] = dimension
    url = f"{base}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/json",
        "User-Agent": "datalabs-clarity-export/1.0"})
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8") or "[]")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")[:300]
            if e.code == 429:
                raise QuotaExhausted(body or "Exceeded daily limit") from None
            if e.code in (400, 401, 403):
                raise RuntimeError(f"HTTP {e.code}: {body or 'no body'}") from None
            err = f"HTTP {e.code}: {body}"
        except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
            err = repr(e)
        if attempt == retries:
            raise RuntimeError(err)
        time.sleep(min(30, 2 ** attempt) + random.random())


# ── flattening ───────────────────────────────────────────────────────────────

def flatten(payload, fetched_at: str, days: int, dimension: Optional[str]) -> List[dict]:
    """[{metricName, information:[{...}]}] -> one row per datapoint, fields kept as-is."""
    rows = []
    for block in payload if isinstance(payload, list) else []:
        metric = block.get("metricName", "")
        info = block.get("information") or []
        if isinstance(info, dict):
            info = [info]
        for item in info:
            row = {"fetched_at": fetched_at, "window_days": days,
                   "dimension": dimension or "(none)", "metric": metric}
            if isinstance(item, dict):
                for k, v in item.items():
                    row[k] = json.dumps(v) if isinstance(v, (dict, list)) else v
            else:
                row["value"] = item
            rows.append(row)
    return rows


def append_csv(path: Path, rows: List[dict]) -> None:
    """Append rows; if new columns appear, rewrite the file with the widened header."""
    if not rows:
        return
    existing: List[dict] = []
    header: List[str] = []
    if path.is_file():
        with path.open(newline="", encoding="utf-8") as f:
            rd = csv.DictReader(f)
            header = list(rd.fieldnames or [])
            existing = list(rd) if any(k not in header for r in rows for k in r) else []
    new_cols = [k for r in rows for k in r if k not in header]
    widened = bool(new_cols) and bool(header)
    for k in new_cols:
        if k not in header:
            header.append(k)
    if widened:
        rows = existing + rows
    mode = "w" if (widened or not path.is_file()) else "a"
    with path.open(mode, newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=header, extrasaction="ignore")
        if mode == "w":
            w.writeheader()
        w.writerows(rows)


# ── per project ──────────────────────────────────────────────────────────────

def pick_days(arg: str, state: dict, now: datetime) -> int:
    if arg != "auto":
        return int(arg)
    last = state.get("last_success")
    if not last:
        return 3
    gap = (now - datetime.fromisoformat(last)).total_seconds() / 86400
    return max(1, min(3, math.ceil(gap)))


def export_project(name: str, token: str, args, now: datetime) -> bool:
    root = Path(args.out) / name if args.out else outputs_for(COMPONENT, name)
    root.mkdir(parents=True, exist_ok=True)
    state_path = root / "state.json"
    state = json.loads(state_path.read_text()) if state_path.is_file() else {}
    today = now.strftime("%Y-%m-%d")
    used = state.get("requests", {}).get(today, 0)
    days = pick_days(args.days, state, now)
    run_id = now.strftime("%Y%m%dT%H%M%SZ")
    run_dir = root / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    fetched_at = now.isoformat(timespec="seconds")
    meta = {"project": name, "fetched_at": fetched_at, "window_days": days,
            "calls": [], "errors": []}
    log(f"[{name}] window {days}d, {used}/{DAILY_QUOTA} requests already used today (UTC, local count)")

    ok = True
    for dim in DIMENSIONS:
        label = dim or "(none)"
        if used >= DAILY_QUOTA and not args.ignore_local_quota:
            meta["errors"].append({"dimension": label, "error": "local daily quota reached"})
            log(f"[{name}] skip {label}: local counter says quota is spent")
            ok = False
            continue
        try:
            used += 1  # count before the call: a failed call can still burn quota
            payload = call(token, days, dim, args.base_url)
        except QuotaExhausted as e:
            used = max(used, DAILY_QUOTA)
            meta["errors"].append({"dimension": label, "error": f"429 {e}"})
            log(f"[{name}] 429 daily limit hit at {label}; stopping this project")
            ok = False
            break
        except RuntimeError as e:
            meta["errors"].append({"dimension": label, "error": str(e)})
            log(f"[{name}] {label} failed: {e}")
            ok = False
            if str(e).startswith(("HTTP 401", "HTTP 403")):
                break  # bad token: every further call fails identically
            continue
        (run_dir / f"{(dim or 'none').replace('/', '_')}.json").write_text(
            json.dumps(payload, indent=1), encoding="utf-8")
        rows = flatten(payload, fetched_at, days, dim)
        append_csv(root / "insights.csv", rows)
        meta["calls"].append({"dimension": label, "rows": len(rows)})
        log(f"[{name}] {label}: {len(rows)} datapoints")
        if len(rows) >= 1000:
            log(f"[{name}] WARNING {label} hit the 1,000-row cap; the API cannot page, data is truncated")

    state.setdefault("requests", {})[today] = used
    state["requests"] = {k: v for k, v in sorted(state["requests"].items())[-14:]}
    if meta["calls"]:
        state["last_success"] = fetched_at if ok else state.get("last_success", fetched_at)
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    state_path.write_text(json.dumps(state, indent=1), encoding="utf-8")
    log(f"[{name}] done: {len(meta['calls'])} ok, {len(meta['errors'])} failed -> {root}")
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--project", action="append", help="only this project (repeatable)")
    ap.add_argument("--token", action="append", default=[], metavar="NAME=JWT")
    ap.add_argument("--days", default="auto", choices=["auto", "1", "2", "3"],
                    help="window; auto = sized from the previous run (3 on the first)")
    ap.add_argument("--out", help="output root (default outputs/clarity-export)")
    ap.add_argument("--check", action="store_true", help="list projects, spend no quota")
    ap.add_argument("--ignore-local-quota", action="store_true",
                    help="ignore the local 10/day counter (the server still enforces it)")
    ap.add_argument("--base-url", default=os.environ.get("CLARITY_BASE_URL", BASE_URL))
    args = ap.parse_args()

    projects = discover_projects(args.token)
    if args.project:
        want = {p.lower() for p in args.project}
        missing = want - set(projects)
        if missing:
            sys.exit(f"no token for project(s): {', '.join(sorted(missing))}")
        projects = {k: v for k, v in projects.items() if k in want}
    if not projects:
        sys.exit(f"No Clarity tokens. Put CLARITY_API_TOKEN or CLARITY_TOKEN_<NAME> in {ENV_FILE} "
                 "(Clarity -> Settings -> Data Export -> Generate new API token).")

    now = datetime.now(timezone.utc)
    if args.check:
        for name, tok in projects.items():
            root = Path(args.out) / name if args.out else outputs_for(COMPONENT, name)
            sp = root / "state.json"
            st = json.loads(sp.read_text()) if sp.is_file() else {}
            used = st.get("requests", {}).get(now.strftime("%Y-%m-%d"), 0)
            print(f"{name}: token ...{tok[-6:]}, {used}/{DAILY_QUOTA} used today, "
                  f"last success {st.get('last_success', 'never')}")
        return 0

    results = [export_project(n, t, args, now) for n, t in projects.items()]
    return 0 if all(results) else 3


if __name__ == "__main__":
    sys.exit(main())
