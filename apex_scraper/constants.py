"""
Regexes, tunables, and static data for the APEX lab scraper.
Kept separate from logic so thresholds/patterns can be tuned without touching
crawl/extraction code.
"""
import re

EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I)
ENDPOINT_RE = re.compile(r"""["'](/[a-zA-Z0-9_\-./]{2,100})["']""")

SECRET_PATTERNS = {
    "aws_access_key_id": re.compile(r"AKIA[0-9A-Z]{16}"),
    "aws_secret_like": re.compile(r"(?i)aws.{0,25}(secret|key).{0,3}[:=]\s*['\"][0-9a-zA-Z/+]{40}['\"]"),
    "google_api_key": re.compile(r"AIza[0-9A-Za-z\-_]{35}"),
    "slack_token": re.compile(r"xox[baprs]-[0-9A-Za-z-]{10,48}"),
    "generic_api_key": re.compile(r"(?i)(?:api[_-]?key|apikey)['\"]?\s*[:=]\s*['\"][0-9a-zA-Z\-_]{16,45}['\"]"),
    "jwt": re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    "private_key_block": re.compile(r"-----BEGIN (?:RSA|EC|OPENSSH|PGP|DSA) PRIVATE KEY-----"),
}

SKIP_EXT = {".pdf", ".zip", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp4",
            ".mp3", ".css", ".js", ".ico", ".svg", ".woff", ".woff2"}
RETRY_STATUSES = {408, 425, 429, 500, 502, 503, 504}
BLOCK_LIKE_STATUSES = {403, 429}

MAX_PAGE_BYTES = 5 * 1024 * 1024
JS_RENDER_THRESHOLD = 250
AUTOSAVE_EVERY = 10
MAX_JS_FILES = 300

MAX_BACKOFF_MULTIPLIER = 6.0
BACKOFF_STEP = 1.0
BACKOFF_DECAY = 0.15

INTERESTING_HEADERS = [
    "server", "x-powered-by", "x-generator", "x-drupal-cache",
    "x-aspnet-version", "x-varnish", "via", "x-cache", "cf-ray",
]

CRTSH_URL = "https://crt.sh/?q=%25.{domain}&output=json"
WAYBACK_CDX_URL = "http://web.archive.org/cdx/search/cdx?url={domain}/*&output=json&fl=original&collapse=urlkey&limit=3000"

DEFAULT_UA = "APEX-Lab-Crawler/1.1 (+lab; polite)"

# Realistic, current-generation browser UAs across OS/browser combos. One is chosen
# per crawl session (not per-request) so the traffic looks like a single consistent
# visitor rather than a bot that changes identity mid-session, which is itself a
# detectable signature.
STEALTH_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:130.0) Gecko/20100101 Firefox/130.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15",
    "Mozilla/5.0 (Linux; Android 14; SM-S928B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Mobile Safari/537.36",
]
ACCEPT_LANGUAGES = ["en-US,en;q=0.9", "en-GB,en;q=0.9", "en-US,en;q=0.8,es;q=0.6"]
