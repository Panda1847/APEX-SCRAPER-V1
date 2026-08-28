"""
Pure, side-effect-free helpers: URL normalization/scoping, retry timing,
robots.txt path parsing, and result diffing. No network calls in this module —
kept easily unit-testable in isolation from the crawler.
"""
import random
from urllib.parse import urlparse, urlunparse


def normalize(url, keep_query=True):
    p = urlparse(url.strip())
    scheme = p.scheme or "https"
    if scheme not in {"http", "https"} or not p.netloc:
        return ""
    path = p.path or "/"
    query = p.query if keep_query else ""
    return urlunparse((scheme, p.netloc.lower(), path, "", query, ""))


def same_scope(link, root, subdomains):
    """Only allows descending from root's exact host into its subdomains -
    never up to a parent domain, never sideways to a sibling subdomain."""
    a, b = urlparse(link).netloc, urlparse(root).netloc
    if a == b:
        return True
    return subdomains and a.endswith("." + b)


def parse_retry_after(resp, attempt):
    raw = resp.headers.get("Retry-After") if resp is not None else None
    if raw:
        try:
            return min(float(raw), 30.0)
        except ValueError:
            pass
    return min((2 ** attempt) + random.random(), 12.0)


def parse_robots_paths(raw_text):
    disallow, allow = [], []
    for line in raw_text.splitlines():
        line = line.strip()
        low = line.lower()
        if low.startswith("disallow:"):
            val = line.split(":", 1)[1].strip()
            if val:
                disallow.append(val)
        elif low.startswith("allow:"):
            val = line.split(":", 1)[1].strip()
            if val:
                allow.append(val)
    return {"disallow": sorted(set(disallow)), "allow": sorted(set(allow))}


def compute_diff(old_results, new_results):
    old_urls = {r["url"] for r in old_results}
    new_urls = {r["url"] for r in new_results}

    old_emails, new_emails = set(), set()
    for r in old_results:
        old_emails.update(r.get("emails", []))
    for r in new_results:
        new_emails.update(r.get("emails", []))

    def form_signatures(results):
        sigs = set()
        for r in results:
            for f in r.get("forms", []):
                sigs.add((r["url"], f.get("action", ""), f.get("method", "get"),
                          tuple(sorted(str(i) for i in f.get("inputs", []) if i))))
        return sigs

    old_forms, new_forms = form_signatures(old_results), form_signatures(new_results)

    return {
        "added_pages": sorted(new_urls - old_urls),
        "removed_pages": sorted(old_urls - new_urls),
        "added_emails": sorted(new_emails - old_emails),
        "removed_emails": sorted(old_emails - new_emails),
        "added_forms": [{"url": u, "action": a, "method": m, "inputs": list(i)}
                         for (u, a, m, i) in sorted(new_forms - old_forms)],
        "page_count_old": len(old_urls),
        "page_count_new": len(new_urls),
    }
