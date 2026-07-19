# servicenow-scraper

Export records from any ServiceNow table to CSV or JSON, from the command line, with no dependencies beyond the Python standard library.

```console
$ sn-table incident -q 'active=true^priority=1' --format csv -o p1.csv
sn-table: wrote 3 record(s) to p1.csv
```

## Despite the name, this is an API client

The repo is called `servicenow-scraper`, but nothing here scrapes HTML. It talks to the ServiceNow Table REST API, which is the supported, stable way to get records out of an instance. An earlier version had an HTML-scraping fallback; it was dropped because it was unreliable, required a third-party HTML parser, and produced worse data than the API it sat next to. The name stayed for continuity.

## Why it exists

Pulling a few thousand incidents out of ServiceNow sounds like a one-liner with `curl`, and then you meet the details:

- **Pagination.** The API caps what one request returns, so you page with `sysparm_offset`. Getting the loop to stop correctly — on a short final page, *and* when the total happens to be an exact multiple of the page size — is where naive scripts either drop the last page or loop forever.
- **Rate limits.** Instances return 429 under load. Without backoff you make it worse.
- **Reference fields.** `assigned_to` does not come back as a name. It comes back as `{"link": "...", "value": "46d44a23..."}`, which lands in a CSV cell as unreadable JSON.
- **Credentials.** They belong in the environment, not in your shell history, and they must not appear in a log line when something fails.

This handles all four, and installs nowhere because it needs nothing.

## Requirements

Python 3.10 or newer. That is the entire list — no `pip install`, no virtualenv, no lockfile.

## Install

Clone it and run it:

```bash
git clone https://github.com/natejums/servicenow-scraper.git
cd servicenow-scraper
python3 -m servicenow_scraper --help
```

To get an `sn-table` command on your `PATH`, install the package with `pip install .`. The two invocations are equivalent, and every example below works either way; `python3 -m servicenow_scraper` needs no install step at all.

## Configure

Credentials come from three environment variables:

| Variable | Meaning |
| --- | --- |
| `SN_INSTANCE` | Instance name (`dev12345`) or full hostname (`acme.service-now.com`) |
| `SN_USER` | Username for Basic authentication |
| `SN_PASS` | Password |

```bash
export SN_INSTANCE=dev12345
export SN_USER=api.reader
read -rs SN_PASS && export SN_PASS   # prompts without echoing
```

There is deliberately **no `--password` flag**. Command lines are visible to every user on the box via `ps` and get written to your shell history; an environment variable is the least-bad channel available to a CLI. `--instance` and `--user` do exist, for overriding the environment per invocation.

If a variable is missing, the tool says exactly which one and exits 2:

```console
$ sn-table incident
sn-table: missing required environment variable(s): SN_INSTANCE, SN_USER, SN_PASS
Set them before running, for example:
  export SN_INSTANCE=dev12345
  export SN_USER=api.reader
  read -rs SN_PASS && export SN_PASS
```

## Usage

### CSV, with readable reference fields

`--display-value all` asks ServiceNow for both the raw value and the human-readable one; the CSV writer then picks the readable one for each cell.

```console
$ sn-table incident -q 'active=true^priority=1' --display-value all \
    -f number,short_description,assigned_to,sys_updated_on --format csv
number,short_description,assigned_to,sys_updated_on
INC0010023,"Email delivery delayed for the Sales, EMEA group",Beth Anglin,2026-07-18 09:41:12
INC0010024,"Disk ""sda1"" at 98% on app-prod-04",,2026-07-18 09:52:03
INC0010025,"VPN drops every 30 minutes
Affects remote staff only",Charlie Whitherspoon,2026-07-18 10:04:47
```

Note what happened there without any effort on your part: a comma inside a description, an embedded pair of double quotes, a literal newline in the middle of a record, an unassigned incident that flattened to an empty cell rather than `{"display_value": "", "value": ""}`, and `assigned_to` rendered as `Beth Anglin` instead of a sys_id.

### JSON, structure preserved

JSON output does *not* flatten — nested objects are passed through as the API returned them.

```console
$ sn-table incident -q 'active=true^priority=1' --display-value all \
    -f number,priority,assigned_to --limit 2
[
  {
    "number": {
      "display_value": "INC0010023",
      "value": "INC0010023"
    },
    "priority": {
      "display_value": "1 - Critical",
      "value": "1"
    },
    "assigned_to": {
      "display_value": "Beth Anglin",
      "value": "46d44a23a9fe19810012d100cca80666"
    }
  },
  {
    "number": {
      "display_value": "INC0010024",
      "value": "INC0010024"
    },
    "priority": {
      "display_value": "1 - Critical",
      "value": "1"
    },
    "assigned_to": {
      "display_value": "",
      "value": ""
    }
  }
]
```

Note that `--display-value all` wraps **every** field in a `{display_value, value}` pair, not just reference fields — `number` comes back wrapped too, with both members identical. That is why the CSV writer has to unwrap plain scalars as well as references. Under the default `--display-value false`, scalars are bare strings and only reference fields are objects, of the `{link, value}` form.

### Watching pagination and retries

`--verbose` logs every request and every retry to stderr, so stdout stays clean and pipeable. Here the second page came back 429 with a `Retry-After: 2` header, which the client honoured before retrying:

```console
$ sn-table incident --page-size 2 --limit 0 --verbose -f number
sn-table: GET https://dev00001.service-now.com/api/now/table/incident?sysparm_fields=number&sysparm_display_value=false&sysparm_limit=2&sysparm_offset=0
sn-table: received 2 record(s) at offset 0
sn-table: GET https://dev00001.service-now.com/api/now/table/incident?sysparm_fields=number&sysparm_display_value=false&sysparm_limit=2&sysparm_offset=2
sn-table: HTTP 429 from the instance; retrying in 2s (Retry-After)
sn-table: received 1 record(s) at offset 2
```

The password is not in that output, and cannot be: it travels only in the `Authorization` header, and every string the client emits is scrubbed on the way out.

### When something is wrong

Errors name the user and the instance, plus the table where it is relevant, and say what to check:

```console
$ sn-table incident
sn-table: error: authentication failed for user 'api.reader' on dev00001.service-now.com (HTTP 401). Check SN_USER and SN_PASS; if the account uses MFA or SSO, create a dedicated integration user with Basic auth enabled. Server said: User Not Authenticated: Required to provide Auth information
```

Exit codes: `0` success, `1` runtime failure (network, HTTP, unwritable output file), `2` configuration or usage error.

### All options

```
usage: sn-table [-h] [-q QUERY] [-f FIELDS] [--display-value {false,true,all}]
                [--exclude-reference-link] [-n N] [--page-size N]
                [--format {json,csv}] [-o PATH] [--instance INSTANCE]
                [--user USER] [--timeout SECONDS] [--retries N] [-v]
                [--version]
                table

positional arguments:
  table                 table system name, e.g. incident, sys_user,
                        change_request

options:
  -h, --help            show this help message and exit
  -q, --query QUERY     encoded sysparm_query, e.g. 'active=true^priority=1'
  -f, --fields FIELDS   comma-separated list of fields to return (default: all
                        fields)
  --display-value {false,true,all}
                        sysparm_display_value: 'false' returns raw values and
                        sys_ids, 'true' returns display text, 'all' returns
                        both (default: false)
  --exclude-reference-link
                        omit the API 'link' member from reference fields
  -n, --limit N         maximum records to fetch; 0 means no limit (default:
                        1000)
  --page-size N         records requested per API call (default: 500)
  --format {json,csv}   output format (default: json)
  -o, --output PATH     write to PATH instead of stdout
  --instance INSTANCE   override $SN_INSTANCE
  --user USER           override $SN_USER
  --timeout SECONDS     per-request timeout (default: 30.0)
  --retries N           retries after a failed attempt, for HTTP 429/5xx and
                        network errors (default: 4)
  -v, --verbose         log requests and retries to stderr (never prints the
                        password)
  --version             show program's version number and exit
```

Note the default `--limit 1000`. It is there so an exploratory command against a large table does not pull half a million records by accident; pass `--limit 0` when you genuinely want everything. If a run stops because it hit the cap, the CLI says so on stderr rather than letting a truncated export pass for a complete one:

```console
$ sn-table incident -q priority=1 --format csv -o p1.csv
sn-table: wrote 1000 record(s) to p1.csv
sn-table: stopped at the --limit of 1000 record(s); there may be more - pass --limit 0 to fetch everything
```

## Use as a library

```python
from servicenow_scraper import Credentials, TableClient

client = TableClient(Credentials.from_env(), timeout=15)

for record in client.iter_records(
    "incident", query="active=true", fields=["number", "state"], page_size=200
):
    print(record["number"], record["state"])
```

`iter_records` is a generator that fetches each page only when you reach it, so you can process a large table without holding it all in memory. `fetch_all` is the eager equivalent. The constructor also accepts `transport=` and `sleep=` callables, which is how the test suite drives the whole client without a network.

## How the tricky parts behave

**Pagination terminates on three independent conditions**, and none of the common paths wastes a request: a page shorter than the one requested is the last page; an empty page ends the walk, which is the case where the record count is an exact multiple of the page size and the previous page looked full; and once `--limit` records have been collected, no further request is made. If an instance ignores `sysparm_limit` and returns more than asked for, the surplus is discarded so offsets stay consistent.

**Retries** cover HTTP 429, any 5xx, and network-level failures (DNS, connection reset, timeout). The delay is exponential — 0.5s, 1s, 2s, 4s, 8s, capped at 30s — and a `Retry-After` header takes precedence when the server sends one, in either the delay-seconds or the HTTP-date form. `Retry-After` is clamped to 60 seconds so a misconfigured gateway cannot park your terminal for an hour. There is no jitter: this is one process making sequential requests, so there is no fleet to de-synchronise. The retry budget is per page, not per run.

**Credentials** travel only in the `Authorization` header, never in a URL or a log line. `Credentials.__repr__` masks the password so it cannot leak through a traceback or a debugger, and all error text is filtered before it is raised or logged, which covers the case where the *server* echoes something back. Redirects to a different host or to plain HTTP are refused outright, because `urllib` copies request headers onto a redirect target and would otherwise carry your password off-instance. That refusal raises `RedirectRefused`, which is deliberately not a `TransportError` and so is never retried — the outcome of a policy decision cannot change on a second attempt, and retrying would only sleep and re-hit the SSO endpoint four more times.

**Input validation** happens before anything reaches a URL: table names are restricted to letters, digits and underscores, and instance names to hostname characters, so neither can smuggle in a path segment or an extra query parameter.

## Limitations

Worth knowing before you rely on this:

- **Read-only.** GET against the Table API only. No create, update or delete, and no other API surface (Aggregate, Import Set, Attachment).
- **Basic authentication only.** No OAuth, no MFA. Instances that force SSO will not work with this; you need an integration user with Basic auth enabled. If the instance redirects to an SSO portal, the client refuses the redirect and says so rather than failing obscurely.
- **The CLI holds all records in memory.** CSV needs the full key union before it can write a header, so the CLI collects everything before writing. Millions of rows will hurt. The library's `iter_records` streams if you need that.
- **CSV is lossy by design.** Nested objects that are not reference fields are written as compact JSON inside a single cell, and `--display-value all` keeps only the readable member. Use `--format json` when you need the full structure.
- **No CSV-injection escaping.** A field starting with `=`, `+`, `-` or `@` is written literally, so a spreadsheet may treat it as a formula. This is a deliberate choice not to corrupt your data; sanitise downstream if you are feeding it to Excel.
- **Never tested against a live instance.** The test suite mocks the HTTP layer, and every sample output in this README was produced against a fake instance with a mocked transport — the data is synthetic. Request construction, pagination, retry behaviour, error mapping and parsing are all well covered; what has never been exercised is a real ServiceNow endpoint answering over a real socket.
- **`pip install .` is untested.** The `pyproject.toml` is written and the package layout is standard, but this was authored in an environment with no package installer available. `python3 -m servicenow_scraper` is the path that has actually been run.
- **Only Python 3.13 has actually been exercised.** `requires-python` declares a floor of 3.10 and nothing in the source reaches past that floor knowingly, but the suite has only ever been run on 3.13. Treat 3.10 through 3.12 as expected-to-work rather than verified.

## Development

No dependencies, so there is no setup step:

```console
$ python3 -m unittest discover
................................................................................................................................................................
----------------------------------------------------------------------
Ran 160 tests in 0.254s

OK
```

The suite makes no network calls. The client's HTTP transport and sleep function are constructor arguments, so tests replay scripted responses and assert the exact backoff delays. Coverage is concentrated where the logic is: URL and query construction, every pagination termination boundary, the backoff schedule and `Retry-After` parsing, status-to-error mapping, CSV flattening and quoting, credential redaction, and CLI exit codes. Docstring examples are executed as part of the run.

## License

MIT — see [LICENSE](LICENSE).
