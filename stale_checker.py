#!/usr/bin/env python3
"""Stale Job Checker — validates job URLs and detects expired/removed postings.

Checks job listing URLs across major platforms (Greenhouse, Workday, Glassdoor,
Indeed, ClearanceJobs) and detects expired/removed postings via API checks,
HTTP status codes, and expiry text pattern matching.

Usage (standalone):
    echo "https://boards.greenhouse.io/company/jobs/12345" | python check_urls.py
    python check_urls.py urls.txt -v

Usage (with database):
    DATABASE_URL=postgres://... python stale_checker.py --min-fit STRONG --dry-run
    DATABASE_URL=postgres://... python stale_checker.py --profile myprofile
"""
import argparse
import os
import re
import sys
import time
from typing import List, Tuple
from urllib.parse import urlparse

import requests

# ---------------------------------------------------------------------------
# Staleness detection patterns
# ---------------------------------------------------------------------------

_STALE_PATTERNS = [
    re.compile(r"page\s+you\s+are\s+looking\s+for\s+doesn.t\s+exist", re.I),
    re.compile(r"job\s+expired", re.I),
    re.compile(r"this\s+job\s+is\s+no\s+longer\s+available", re.I),
    re.compile(r"position\s+has\s+been\s+filled", re.I),
    re.compile(r"this\s+position\s+is\s+no\s+longer\s+open", re.I),
    re.compile(r"listing\s+is\s+no\s+longer\s+active", re.I),
    re.compile(r"job\s+listing\s+is\s+(?:closed|expired|inactive)", re.I),
    re.compile(r"this\s+job\s+(?:posting|listing)\s+has\s+(?:been\s+)?(?:closed|removed)", re.I),
    re.compile(r"no\s+longer\s+(?:accepting|taking)\s+applications", re.I),
]

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/json,*/*",
}


# ---------------------------------------------------------------------------
# Core library function — works standalone, no DB needed
# ---------------------------------------------------------------------------

def check_url_staleness(url: str) -> Tuple[bool, str]:
    """Check if a job URL is stale. Returns (is_stale, reason).

    This is the core detection function. It requires only the `requests` library
    and does not need a database connection.

    Args:
        url: The job listing URL to check.

    Returns:
        A tuple of (is_stale, reason) where is_stale is True if the job posting
        appears to be expired/removed, and reason is a short string describing
        the detection method (e.g. "greenhouse_404", "workday_active").
    """
    if not url:
        return False, "no_url"

    parsed = urlparse(url)
    host = parsed.hostname or ""

    # --- Greenhouse API check (fast, reliable) ---
    if "boards-api.greenhouse.io" in host or "boards.greenhouse.io" in host:
        # Try the API endpoint for exact status
        api_url = url
        if "boards.greenhouse.io" in host and "/jobs/" in url:
            # Convert board URL to API URL
            match = re.search(r"/boards/([^/]+)/jobs/(\d+)", url)
            if match:
                slug, job_id = match.groups()
                api_url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}"

        try:
            resp = requests.get(api_url, headers=_HEADERS, timeout=10)
            if resp.status_code == 404:
                return True, "greenhouse_404"
            if resp.status_code == 200:
                return False, "greenhouse_active"
        except requests.RequestException:
            return False, "network_error"  # Don't mark stale on network issues

    # --- Workday check (use CXS JSON API for reliable detection) ---
    if ".myworkdayjobs.com" in host:
        # Convert HTML URL to CXS API URL
        # Pattern: https://{tenant}.{wd}.myworkdayjobs.com/en-US/{site}/job/{path}/{requisition}
        # API:     https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/job/{path}/{requisition}
        wd_match = re.match(
            r"https?://([^.]+)\.(wd\d+)\.myworkdayjobs\.com/(?:en-US/)?([^/]+)/job/(.+)",
            url,
        )
        if wd_match:
            tenant, wd_num, site, job_path = wd_match.groups()
            api_url = f"https://{tenant}.{wd_num}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/job/{job_path}"
            try:
                api_headers = {**_HEADERS, "Accept": "application/json"}
                resp = requests.get(api_url, headers=api_headers, timeout=15)
                if resp.status_code == 404:
                    return True, "workday_api_404"
                if resp.status_code == 200:
                    try:
                        data = resp.json()
                        # Valid Workday job response has jobPostingInfo
                        if "jobPostingInfo" in data:
                            return False, "workday_active"
                        # Empty/error response = stale
                        return True, "workday_api_empty"
                    except (ValueError, KeyError):
                        return True, "workday_api_invalid"
                if resp.status_code >= 400:
                    return True, f"workday_api_{resp.status_code}"
            except requests.RequestException:
                pass  # Fall through to HTML check

        # Fallback: HTML check
        try:
            resp = requests.get(url, headers=_HEADERS, timeout=15, allow_redirects=True)
            if resp.status_code == 404:
                return True, "workday_404"
            text = resp.text[:5000]
            if re.search(r"page\s+you\s+are\s+looking\s+for\s+doesn.t\s+exist", text, re.I):
                return True, "workday_not_found"
            return False, "workday_active"
        except requests.RequestException:
            return False, "network_error"

    # --- Glassdoor check ---
    if "glassdoor.com" in host:
        try:
            resp = requests.get(url, headers=_HEADERS, timeout=15, allow_redirects=True)
            if resp.status_code == 404:
                return True, "glassdoor_404"
            text = resp.text[:30000]  # Glassdoor embeds expiry in JSON/HTML data
            # Check various expiry patterns in Glassdoor HTML/JSON payloads
            if re.search(r"job\s*expired", text, re.I):
                return True, "glassdoor_expired"
            if re.search(r'"ageInDays"\s*:\s*-1', text):
                return True, "glassdoor_expired_age"
            if re.search(r'"expired"\s*:\s*true', text, re.I):
                return True, "glassdoor_expired_flag"
            if re.search(r"This job from .+ is no longer available", text, re.I):
                return True, "glassdoor_no_longer_available"
            return False, "glassdoor_active"
        except requests.RequestException:
            return False, "network_error"

    # --- Indeed check ---
    if "indeed.com" in host:
        try:
            resp = requests.get(url, headers=_HEADERS, timeout=15, allow_redirects=True)
            if resp.status_code == 404:
                return True, "indeed_404"
            text = resp.text[:10000]
            if re.search(r"no\s+longer\s+available", text, re.I):
                return True, "indeed_expired"
            if re.search(r"this\s+job\s+has\s+expired", text, re.I):
                return True, "indeed_expired"
            return False, "indeed_active"
        except requests.RequestException:
            return False, "network_error"

    # --- ClearanceJobs check ---
    if "clearancejobs.com" in host:
        try:
            resp = requests.get(url, headers=_HEADERS, timeout=15, allow_redirects=True)
            if resp.status_code == 404:
                return True, "clearancejobs_404"
            text = resp.text[:10000]
            for pat in _STALE_PATTERNS:
                if pat.search(text):
                    return True, "clearancejobs_expired"
            return False, "clearancejobs_active"
        except requests.RequestException:
            return False, "network_error"

    # --- Generic check ---
    try:
        resp = requests.get(url, headers=_HEADERS, timeout=15, allow_redirects=True)
        if resp.status_code == 404:
            return True, "http_404"
        if resp.status_code >= 400:
            return False, f"http_{resp.status_code}"  # Don't mark stale on auth errors etc.
        text = resp.text[:10000]
        for pat in _STALE_PATTERNS:
            if pat.search(text):
                return True, f"stale_pattern:{pat.pattern[:40]}"
        return False, "active"
    except requests.RequestException:
        return False, "network_error"


# ---------------------------------------------------------------------------
# DB-integrated runner (requires psycopg2 + DATABASE_URL)
# ---------------------------------------------------------------------------

def _get_db_url() -> str:
    """Get database URL from environment variable."""
    return os.environ.get("DATABASE_URL", "")


def run_stale_check(
    profile: str = None,
    min_fit: str = "MODERATE",
    dry_run: bool = False,
) -> dict:
    """Check all scored jobs for staleness and mark dead ones in DB.

    Requires DATABASE_URL environment variable and psycopg2. Queries the
    job_fit_scores table for scored jobs, checks each URL for staleness,
    and marks stale jobs in the scraped_jobs table.

    Args:
        profile: Optional profile name to filter by.
        min_fit: Minimum fit label to check ("STRONG", "MODERATE", or "WEAK").
        dry_run: If True, report results without writing to the database.

    Returns:
        A dict with keys: checked, stale, active, errors, details.
    """
    import psycopg2
    from psycopg2.extras import RealDictCursor

    db_url = _get_db_url()
    if not db_url:
        print("ERROR: DATABASE_URL environment variable not set", file=sys.stderr)
        return {"error": "no_db"}

    conn = psycopg2.connect(db_url, cursor_factory=RealDictCursor, connect_timeout=5)

    # Build fit label filter
    fit_labels = ["STRONG"]
    if min_fit in ("MODERATE", "WEAK"):
        fit_labels.append("MODERATE")
    if min_fit == "WEAK":
        fit_labels.append("WEAK")

    # Query scored jobs that are NOT already stale
    where_clauses = [
        "f.fit_label = ANY(%s)",
        "f.disqualified = FALSE",
    ]
    params: list = [fit_labels]

    if profile:
        where_clauses.append("f.profile = %s")
        params.append(profile)

    query = f"""
        SELECT f.job_url, f.job_title, f.company, f.fit_label, f.profile,
               s.id as scraped_job_id, s.is_stale,
               CASE f.fit_label
                   WHEN 'STRONG' THEN 1
                   WHEN 'MODERATE' THEN 2
                   WHEN 'WEAK' THEN 3
                   ELSE 4
               END as fit_order
        FROM job_fit_scores f
        LEFT JOIN scraped_jobs s ON s.job_url = f.job_url
        WHERE {' AND '.join(where_clauses)}
          AND (s.is_stale = FALSE OR s.id IS NULL)
        GROUP BY f.job_url, f.job_title, f.company, f.fit_label, f.profile,
                 s.id, s.is_stale
        ORDER BY fit_order, f.job_title
    """

    cur = conn.cursor()
    cur.execute(query, params)
    rows = cur.fetchall()

    print(f"\n{'='*60}")
    print(f"STALE JOB CHECKER")
    print(f"{'='*60}")
    print(f"Checking {len(rows)} scored jobs (fit >= {min_fit})")
    if profile:
        print(f"Profile: {profile}")
    if dry_run:
        print("DRY RUN — no DB writes")
    print()

    stale_ids = []
    stale_urls = []
    results = {"checked": 0, "stale": 0, "active": 0, "errors": 0, "details": []}

    for i, row in enumerate(rows):
        url = row["job_url"]
        title = row["job_title"]
        company = row["company"]
        fit = row["fit_label"]
        sid = row["scraped_job_id"]

        is_stale, reason = check_url_staleness(url)
        results["checked"] += 1

        status_icon = "STALE" if is_stale else "OK" if "active" in reason else "?"
        print(f"  [{i+1:3d}/{len(rows)}] {status_icon:5s} | {fit:8s} | {company:30s} | {title[:50]}")
        if is_stale:
            print(f"          Reason: {reason}")
            print(f"          URL: {url}")

        results["details"].append({
            "url": url, "title": title, "company": company,
            "fit_label": fit, "is_stale": is_stale, "reason": reason,
        })

        if is_stale:
            results["stale"] += 1
            if sid:
                stale_ids.append(sid)
            stale_urls.append(url)
        elif "error" in reason:
            results["errors"] += 1
        else:
            results["active"] += 1

        # Rate limit: ~1 req/sec to be polite
        if i < len(rows) - 1:
            time.sleep(0.5)

    # Mark stale in scraped_jobs
    if stale_ids and not dry_run:
        cur.execute(
            "UPDATE scraped_jobs SET is_stale = TRUE WHERE id = ANY(%s::uuid[])",
            (stale_ids,)
        )
        conn.commit()
        print(f"\n  Marked {len(stale_ids)} scraped_jobs as is_stale=TRUE")

    # Also mark stale via URL match for jobs not joined by exact URL
    if stale_urls and not dry_run:
        cur.execute(
            "UPDATE scraped_jobs SET is_stale = TRUE WHERE job_url = ANY(%s) AND is_stale = FALSE",
            (stale_urls,)
        )
        extra = cur.rowcount
        conn.commit()
        if extra:
            print(f"  Marked {extra} additional scraped_jobs by URL match")

    # Delete stale fit scores so they don't pollute future rankings
    if stale_urls and not dry_run:
        cur.execute(
            "DELETE FROM job_fit_scores WHERE job_url = ANY(%s) AND reviewer_decision IS NULL",
            (stale_urls,)
        )
        deleted = cur.rowcount
        conn.commit()
        if deleted:
            print(f"  Deleted {deleted} stale fit scores (preserved HITL-reviewed)")

    cur.close()
    conn.close()

    print(f"\n{'='*60}")
    print(f"RESULTS: {results['checked']} checked, {results['stale']} stale, "
          f"{results['active']} active, {results['errors']} errors")
    print(f"{'='*60}\n")

    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check scored job URLs for staleness")
    parser.add_argument("--profile", type=str, default=None,
                        help="Check only one profile")
    parser.add_argument("--min-fit", default="MODERATE",
                        choices=["STRONG", "MODERATE", "WEAK"],
                        help="Minimum fit label to check (default: MODERATE)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Don't write to DB, just report")
    args = parser.parse_args()

    results = run_stale_check(
        profile=args.profile,
        min_fit=args.min_fit,
        dry_run=args.dry_run,
    )
    sys.exit(0 if results.get("error") is None else 1)
