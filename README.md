# Stale Job Checker

Validates job listing URLs and detects expired/removed postings across major job platforms.

## Supported Platforms

| Platform | Detection Method |
|----------|-----------------|
| **Greenhouse** | API 404 check |
| **Workday** | CXS JSON API + HTML fallback |
| **Glassdoor** | Expiry flags in HTML/JSON |
| **Indeed** | "No longer available" text |
| **ClearanceJobs** | Stale pattern matching |
| **Generic** | HTTP 404 + 10 expiry text patterns |

## Quick Start

```bash
# Check URLs from a file
python check_urls.py urls.txt

# Pipe URLs
echo "https://boards.greenhouse.io/company/jobs/12345" | python check_urls.py

# Verbose output (show active jobs too)
python check_urls.py urls.txt -v
```

## As a Library

```python
from stale_checker import check_url_staleness

is_stale, reason = check_url_staleness("https://boards.greenhouse.io/acme/jobs/99999")
print(f"Stale: {is_stale}, Reason: {reason}")
# Stale: True, Reason: greenhouse_404
```

## With Database Integration

Set `DATABASE_URL` and use `run_stale_check()` to validate scored jobs and mark them stale in PostgreSQL.

```bash
DATABASE_URL=postgres://... python stale_checker.py --min-fit STRONG --dry-run
```

## Requirements

```
requests>=2.28
psycopg2-binary>=2.9  # optional, for DB integration
```

## License

MIT
