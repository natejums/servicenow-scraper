# ServiceNow Scraper

Simple Python tool to fetch ServiceNow table data via the Table REST API (preferred) or scrape a public HTML page as a fallback.

Requirements:

```bash
pip install -r requirements.txt
```

Examples:

- API (paginated, CSV output, analysis):

```bash
export SN_INSTANCE=dev12345
export SN_USER=admin
export SN_PASS=secret
python3 servicenow_scrape.py --table incident --query "active=true" --csv incidents.csv --analyze --summary-out summary.json --limit 5000 --page-size 500
```

- Scrape a public page and save JSON:

```bash
python3 servicenow_scrape.py --scrape-url "https://example.com/public-list" --out scraped.json
```
