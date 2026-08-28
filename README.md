# APEX Lab Scraper

Authorized-lab web recon crawler. Robots.txt aware, rate-limited, scope-locked.

> **Only crawl targets you are explicitly authorized to test.** This tool is built
> for authorized red-team/penetration-testing engagements and lab research —
> respect scope, get sign-off, don't point it at anything you don't own or have
> written permission to assess.

## Features

- **Core crawl**: BFS crawler with robots.txt compliance, sitemap seeding, scope
  containment (never climbs to parent domains or sideways to sibling subdomains),
  retry/backoff on transient errors, response-size capping.
- **Extraction goals**: `emails`, `titles`, `links`, `forms`, `css`, `fingerprint`,
  `comments`, `jsintel`, or `all`.
- **Fingerprinting**: `<meta generator>`, infra response headers (`Server`,
  `X-Powered-By`, etc.), `Set-Cookie` names (attributes stripped, values never
  captured).
- **JS asset mining** (`jsintel`): fetches every `<script src>`, regexes out
  candidate API endpoints and common secret patterns (AWS keys, Google API keys,
  Slack tokens, JWTs, private-key blocks).
- **Deep recon**: HTML comment harvesting, robots.txt Disallow/Allow path
  intelligence (reported, never force-fetched), unique query-parameter collection
  for fuzzing wordlists.
- **Passive external enrichment** (`--external-recon`): certificate-transparency
  lookups (crt.sh) and Wayback Machine CDX history to find subdomains/orphaned
  URLs nothing on the live site links to anymore.
- **JS-render fallback** (`--render-js`, optional Playwright dependency): renders
  near-empty (SPA) pages with a headless browser before extraction.
- **Resume**: periodic autosave, graceful shutdown on `SIGTERM`/`SIGINT`,
  `--resume` to continue an interrupted crawl exactly where it left off.
- **Diff**: `--diff-against` / `--diff-only` to compare crawls over time for new
  pages, emails, or forms.
- **Stealth** (`--stealth`): session-consistent realistic browser UA, referer
  chain spoofing, jittered timing, and adaptive backoff that slows down
  automatically on `403`/`429` responses and eases back off once things look calm.

## Install

```bash
python3 -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -e .

# Optional: JS-render fallback
pip install -e ".[render]"
playwright install chromium
```

Or without editable install, just the runtime deps:
```bash
pip install -r requirements.txt
python3 -m apex_scraper --help
```

## Usage

```bash
# Interactive prompts
apex-scraper

# Quick recon
apex-scraper https://target.lab --yes

# Full deep recon
apex-scraper https://target.lab -g all --depth 3 --yes

# Subdomains + passive OSINT enrichment for maximum surface area
apex-scraper https://target.lab -g all --subdomains --external-recon --yes

# Stealth mode
apex-scraper https://target.lab -g all --stealth --yes

# Long crawl with resume support
apex-scraper https://target.lab -g all --depth 5 --max-visited 5000 --yes
# ...interrupted or killed...
apex-scraper https://target.lab -g all --resume --yes

# Diff two points in time
apex-scraper https://target.lab -g all --yes --diff-against old_results.json
apex-scraper --diff-only old.json new.json
```

Run `apex-scraper --help` for the full flag reference.

## Output

Each run writes `apex_results_<timestamp>.json` / `.csv` plus companion files
for whichever goals produced data: `_forms.json`, `_links.json`,
`_fingerprints.json`, `_comments.json`, `_jsintel.json`, `_robots_paths.json`,
`_external_recon.json`, `_params.txt`.

## Project layout

```
apex_scraper/
  constants.py    # regexes, tunables, UA pool
  netutils.py     # pure functions: URL scope, retry timing, diffing
  scraper.py      # ApexScraper — the crawl engine
  cli.py          # argument parsing, interactive prompts
tests/
  test_netutils.py       # unit tests, no network
  test_constants.py      # regex unit tests
  test_scraper_unit.py   # ApexScraper method-level tests, no network
  test_integration.py    # full crawls against a local fixture server
  conftest.py             # local HTTP server fixture
```

## Testing

```bash
pip install -e ".[dev]"
pytest -v                      # full suite, ~46 tests
pytest -m "not integration"    # skip the slower live-crawl tests
```

## Known limitations

- No TLS/JA3 fingerprint evasion — `httpx`'s TLS handshake is distinguishable
  from a real browser to anything doing JA3/JA4 fingerprinting (common in
  modern WAFs/CDNs). Header-level stealth doesn't address this.
- `robots.txt` compliance checks always use a stable declared crawler identity
  regardless of `--stealth`'s wire-level User-Agent — this is intentional (stay
  compliant while not exposing crawler identity in traffic), not a bug.
- Playwright/JS-render fallback isn't available on Termux/Android.

## License

MIT — see `LICENSE`.
