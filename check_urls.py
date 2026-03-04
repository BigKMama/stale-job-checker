#!/usr/bin/env python3
"""Check job URLs for staleness from a file or stdin."""
import sys
import argparse
from stale_checker import check_url_staleness

def main():
    parser = argparse.ArgumentParser(description='Check if job listing URLs are still active')
    parser.add_argument('file', nargs='?', type=argparse.FileType('r'), default=sys.stdin,
                        help='File with URLs (one per line), or pipe from stdin')
    parser.add_argument('--verbose', '-v', action='store_true')
    args = parser.parse_args()

    stale_count = 0
    total = 0
    for line in args.file:
        url = line.strip()
        if not url or url.startswith('#'):
            continue
        total += 1
        is_stale, reason = check_url_staleness(url)
        status = 'STALE' if is_stale else 'ACTIVE'
        if args.verbose or is_stale:
            print(f'{status:6s} | {reason:30s} | {url}')
        if is_stale:
            stale_count += 1

    print(f'\n{total} checked, {stale_count} stale, {total - stale_count} active')

if __name__ == '__main__':
    main()
