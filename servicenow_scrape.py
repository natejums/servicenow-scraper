#!/usr/bin/env python3
"""
servicenow_scrape.py

Simple ServiceNow fetcher that prefers the Table REST API (recommended).
If API credentials are not provided, it can attempt a basic HTML scrape of a public page.

Usage examples:
  - Using API:
      export SN_INSTANCE="dev12345"
      export SN_USER="admin"
      export SN_PASS="secret"
      python3 servicenow_scrape.py --table incident --query "active=true" --out incidents.json

  - Scraping a public URL (no auth):
      python3 servicenow_scrape.py --scrape-url "https://example.com/servicenow-public-list" --out scraped.json

Requires: `requests` and optionally `beautifulsoup4` for scraping.
Install: `pip install requests beautifulsoup4`
"""

import os
import sys
import json
import argparse


def fetch_api(instance, user, password, table="incident", query=None, limit=1000):
    import requests
    if not instance:
        raise ValueError("ServiceNow instance host is required for API calls")
    # allow passing full host (contains dot) or short instance name
    if "." in instance:
        host = instance
    else:
        host = f"{instance}.service-now.com"
    url = f"https://{host}/api/now/table/{table}"
    params = {}
    if query:
        params["sysparm_query"] = query
    params["sysparm_limit"] = str(limit)

    resp = requests.get(url, auth=(user, password), params=params, headers={"Accept": "application/json"}, timeout=30)
    resp.raise_for_status()
    data = resp.json()
    # The API returns a `result` array
    return data.get("result", data)


def fetch_api_paginated(instance, user, password, table="incident", query=None, limit=10000, page_size=1000):
    """Fetch records using sysparm_limit and sysparm_offset pagination.

    Returns a list of records (may be large).
    """
    import requests
    if not instance:
        raise ValueError("ServiceNow instance host is required for API calls")
    if "." in instance:
        host = instance
    else:
        host = f"{instance}.service-now.com"
    url = f"https://{host}/api/now/table/{table}"

    results = []
    offset = 0
    remaining = limit
    headers = {"Accept": "application/json"}

    while remaining > 0:
        params = {
            "sysparm_limit": str(min(page_size, remaining)),
            "sysparm_offset": str(offset),
        }
        if query:
            params["sysparm_query"] = query

        resp = requests.get(url, auth=(user, password), params=params, headers=headers, timeout=60)
        resp.raise_for_status()
        data = resp.json()
        page = data.get("result", data)
        if not page:
            break
        results.extend(page)
        fetched = len(page)
        if fetched < min(page_size, remaining):
            break
        offset += fetched
        remaining -= fetched

    return results


def scrape_html(url):
    try:
        import requests
        from bs4 import BeautifulSoup
    except Exception as e:
        raise RuntimeError("Scraping requires requests and beautifulsoup4: pip install requests beautifulsoup4")

    resp = requests.get(url, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    # Naive approach: find the first <table> and extract headers+rows
    table = soup.find("table")
    if not table:
        # fallback: find repeated item blocks (very generic)
        items = []
        for row in soup.select(".list_row, .item, .record"):
            text = " ".join(t.strip() for t in row.stripped_strings)
            if text:
                items.append({"text": text})
        return items

    headers = [th.get_text(strip=True) for th in table.select("thead th")] or [th.get_text(strip=True) for th in table.select("tr th")]
    rows = []
    for tr in table.select("tbody tr") or table.select("tr")[1:]:
        cells = [td.get_text(strip=True) for td in tr.find_all(["td", "th"])]
        if headers and len(cells) == len(headers):
            rows.append(dict(zip(headers, cells)))
        else:
            rows.append({f"col{i}": v for i, v in enumerate(cells)})
    return rows


def write_out(data, out_path=None):
    text = json.dumps(data, indent=2, ensure_ascii=False)
    if out_path:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(text)
        try:
            count = len(data)
        except Exception:
            count = "?"
        print(f"Wrote {count} records to {out_path}")
    else:
        print(text)


def write_csv(records, csv_path):
    import csv

    if not records:
        print("No records to write to CSV")
        return

    # Collect union of keys across records
    keys = []
    seen = set()
    for r in records:
        for k in r.keys():
            if k not in seen:
                seen.add(k)
                keys.append(k)

    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=keys)
        writer.writeheader()
        for r in records:
            # Ensure all values are simple strings
            row = {k: (format_value(r.get(k)) if k in r else "") for k in keys}
            writer.writerow(row)

    print(f"Wrote CSV with {len(records)} rows to {csv_path}")


def format_value(v):
    if v is None:
        return ""
    if isinstance(v, (str, int, float)):
        return v
    # If it's a dict (like reference), try to extract display value
    if isinstance(v, dict):
        # common display fields
        for candidate in ("display_value", "value", "name", "sys_id"):
            if candidate in v:
                return v[candidate]
        # fall back to JSON string
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def analyze_data(records, fields=("priority", "state", "assigned_to")):
    """Produce simple summary counts for given fields and top values."""
    from collections import Counter

    summary = {"total": len(records), "counts": {}}
    for f in fields:
        c = Counter()
        for r in records:
            v = r.get(f)
            if isinstance(v, dict):
                # try display
                v = v.get("display_value") or v.get("value") or v.get("name") or json.dumps(v, ensure_ascii=False)
            c[format_value(v)] += 1
        summary["counts"][f] = c.most_common(20)

    # Example: top assignees
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description="ServiceNow fetcher (API preferred, HTML scrape fallback)")
    parser.add_argument("--instance", help="ServiceNow instance name or host (e.g. dev12345 or dev12345.service-now.com)")
    parser.add_argument("--user", help="API username (or set SN_USER)")
    parser.add_argument("--password", help="API password (or set SN_PASS)")
    parser.add_argument("--table", default="incident", help="Table name to query via Table API (default: incident)")
    parser.add_argument("--query", help="Encoded sysparm_query for the Table API (e.g. 'active=true')")
    parser.add_argument("--scrape-url", help="Public URL to scrape if API credentials are not available")
    parser.add_argument("--out", help="Output file (JSON). If omitted prints to stdout")
    parser.add_argument("--limit", type=int, default=1000, help="sysparm_limit for API calls (default 1000)")

    args = parser.parse_args(argv)

    instance = args.instance or os.getenv("SN_INSTANCE")
    user = args.user or os.getenv("SN_USER")
    password = args.password or os.getenv("SN_PASS")
    table = args.table

    data = None
    # Prefer API if user+password provided
    if user and password and instance:
        try:
            data = fetch_api(instance, user, password, table=table, query=args.query, limit=args.limit)
        except Exception as e:
            print(f"API fetch failed: {e}", file=sys.stderr)
            data = None

    # If API not used or failed, try scraping URL if provided
    if data is None:
        if args.scrape_url:
            try:
                data = scrape_html(args.scrape_url)
            except Exception as e:
                print(f"HTML scrape failed: {e}", file=sys.stderr)
                sys.exit(1)
        else:
            print("No API credentials succeeded and no --scrape-url provided.", file=sys.stderr)
            parser.print_help()
            sys.exit(2)

    write_out(data, args.out)


if __name__ == "__main__":
    main()
