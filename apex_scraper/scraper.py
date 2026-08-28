"""
Core crawl engine: ApexScraper. Authorized-lab web recon crawler — robots.txt
aware, rate-limited, scope-locked. Only crawl targets you are explicitly
authorized to test.
"""
import asyncio
import csv
import json
import logging
import random
import re
import signal
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup, Comment

from .constants import (
    EMAIL_RE, ENDPOINT_RE, SECRET_PATTERNS, SKIP_EXT, RETRY_STATUSES,
    BLOCK_LIKE_STATUSES, MAX_PAGE_BYTES, JS_RENDER_THRESHOLD, AUTOSAVE_EVERY,
    MAX_JS_FILES, MAX_BACKOFF_MULTIPLIER, BACKOFF_STEP, BACKOFF_DECAY,
    INTERESTING_HEADERS, CRTSH_URL, WAYBACK_CDX_URL, DEFAULT_UA,
    STEALTH_USER_AGENTS, ACCEPT_LANGUAGES,
)
from .netutils import normalize, same_scope, parse_retry_after, parse_robots_paths, compute_diff

log = logging.getLogger("APEX")


class ApexScraper:
    def __init__(self, start_url, goals, max_depth=2, concurrency=4, delay=0.6,
                 max_visited=1500, keep_query=True, subdomains=False, css_selector="",
                 render_js=False, resume=False, state_file=None, external_recon=False,
                 stealth=False, user_agent=None, fake_referer=False):
        self.start_url = normalize(start_url)
        self.goals = goals
        self.max_depth = max_depth
        self.concurrency = concurrency
        self.delay = delay
        self.max_visited = max_visited
        self.keep_query = keep_query
        self.subdomains = subdomains
        self.css_selector = css_selector
        self.render_js = render_js
        self.resume = resume
        self.state_file = state_file
        self.external_recon = external_recon

        self.stealth = stealth
        # One UA for the whole session — real browsers don't rotate identity mid-visit.
        if user_agent:
            self.user_agent = user_agent
        elif stealth:
            self.user_agent = random.choice(STEALTH_USER_AGENTS)
        else:
            self.user_agent = DEFAULT_UA
        self.accept_language = random.choice(ACCEPT_LANGUAGES) if stealth else "en-US,en;q=0.9"
        self.fake_referer = fake_referer or stealth
        self.jitter_frac = 0.4 if stealth else 0.15
        self.referer_map = {}           # url -> referer url, first-discovery wins
        self.block_score = 0.0          # adaptive backoff level, grows on 403/429, decays on 200

        self.visited = set()
        self.queued = set()
        self.frontier = {}
        self.results = []
        self.robots = {}
        self.robots_locks = {}
        self.robots_paths = {}          # origin -> {"disallow": [...], "allow": [...]}
        self.stop = asyncio.Event()
        self.sem = asyncio.Semaphore(concurrency)
        self.errors = 0
        self.query_params_seen = set()

        self.js_seen = set()
        self.js_intel = []              # [{js_url, source_page, endpoints, secrets}]

        self.external_hosts = set()
        self.external_archived = set()

        self._browser = None
        self._pw_ctx = None

    # ---------- stealth timing / backoff ----------

    def register_response(self, status):
        """Adaptive backoff: ramp delay up on signs of blocking (403/429), ease it
        back down gradually once responses look normal again. Bounded so it can't
        run away to an unusable crawl speed."""
        if status in BLOCK_LIKE_STATUSES:
            if self.block_score == 0:
                log.warning("Block-like response (%s) — engaging adaptive backoff", status)
            self.block_score = min(self.block_score + BACKOFF_STEP, MAX_BACKOFF_MULTIPLIER)
        elif status == 200 and self.block_score > 0:
            self.block_score = max(self.block_score - BACKOFF_DECAY, 0.0)

    def current_delay(self):
        base = self.delay * (1 + self.block_score)
        return base + random.uniform(0, base * self.jitter_frac)

    def build_headers(self, url):
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
            "Accept-Language": self.accept_language,
        }
        referer = self.referer_map.get(url)
        if referer:
            headers["Referer"] = referer
        elif self.fake_referer and url == self.start_url:
            # First request of the session looks like it arrived from a search result
            # rather than a cold direct hit, which is a common bot tell.
            headers["Referer"] = "https://www.google.com/"
        return headers

    # ---------- robots ----------

    async def robots_ok(self, client, url):
        origin = f"{urlparse(url).scheme}://{urlparse(url).netloc}"
        if origin not in self.robots_locks:
            self.robots_locks[origin] = asyncio.Lock()
        async with self.robots_locks[origin]:
            if origin not in self.robots:
                rp = RobotFileParser()
                raw_text = ""
                try:
                    r = await client.get(urljoin(origin, "/robots.txt"), timeout=8.0, follow_redirects=True)
                    if r.status_code == 200:
                        raw_text = r.text
                    rp.parse(raw_text.splitlines() if raw_text else [])
                except httpx.HTTPError:
                    rp.parse([])
                self.robots[origin] = rp
                self.robots_paths[origin] = parse_robots_paths(raw_text)
        # Compliance check always uses a stable declared identity, even in stealth
        # mode where the actual wire User-Agent is a realistic browser string —
        # this keeps robots.txt honored without exposing the crawler's identity
        # in traffic. Most robots.txt rules apply via '*' anyway.
        return self.robots[origin].can_fetch("APEX-Lab-Crawler/1.1", url)

    # ---------- JS render fallback ----------

    async def start_browser(self):
        if not self.render_js:
            return
        try:
            from playwright.async_api import async_playwright
            self._pw_ctx = await async_playwright().start()
            self._browser = await self._pw_ctx.chromium.launch()
            log.info("Playwright JS-render fallback enabled")
        except Exception as exc:
            log.warning("Playwright unavailable (%s); disabling JS-render fallback. "
                        "Install with: pip install playwright && playwright install chromium", exc)
            self.render_js = False

    async def stop_browser(self):
        if self._browser:
            await self._browser.close()
        if self._pw_ctx:
            await self._pw_ctx.stop()

    async def render_with_js(self, url):
        if not self.render_js or not self._browser:
            return None
        try:
            page = await self._browser.new_page(user_agent=self.user_agent)
            await page.goto(url, timeout=15000, wait_until="networkidle")
            content = await page.content()
            await page.close()
            return content
        except Exception as exc:
            log.warning("JS render failed for %s: %s", url, exc)
            return None

    # ---------- fetch ----------

    async def fetch(self, client, url):
        headers = self.build_headers(url)
        async with self.sem:
            await asyncio.sleep(self.current_delay())
            last = None
            for attempt in range(4):
                if self.stop.is_set():
                    return None, {}
                try:
                    resp = await client.get(url, headers=headers, follow_redirects=True, timeout=12.0)
                    last = resp
                    self.register_response(resp.status_code)
                    ctype = resp.headers.get("content-type", "")
                    clen = resp.headers.get("content-length")
                    if clen and clen.isdigit() and int(clen) > MAX_PAGE_BYTES:
                        log.warning("Skip %s: too large (%s bytes)", url, clen)
                        return None, {}
                    if resp.status_code == 200 and "html" in ctype:
                        if len(resp.content) > MAX_PAGE_BYTES:
                            log.warning("Skip %s: body exceeds cap", url)
                            return None, {}
                        return resp.text, dict(resp.headers)
                    if resp.status_code in RETRY_STATUSES and attempt < 3:
                        wait = parse_retry_after(resp, attempt)
                        if resp.status_code in BLOCK_LIKE_STATUSES:
                            wait *= 1 + self.block_score  # lean into the backoff, don't just hope
                        log.warning("Retry %s after %.1fs (%s)", url, wait, resp.status_code)
                        await asyncio.sleep(wait)
                        continue
                    log.warning("Skip %s status=%s type=%s", url, resp.status_code, ctype)
                    return None, {}
                except httpx.HTTPError as exc:
                    self.errors += 1
                    wait = parse_retry_after(last, attempt)
                    log.error("Fetch error %s: %s", url, exc)
                    if attempt < 3:
                        await asyncio.sleep(wait)
            return None, {}

    # ---------- JS asset mining ----------

    async def harvest_js(self, client, js_url, source_page):
        if js_url in self.js_seen or len(self.js_seen) >= MAX_JS_FILES:
            return
        self.js_seen.add(js_url)
        try:
            if not await self.robots_ok(client, js_url):
                return
        except Exception:
            return
        async with self.sem:
            await asyncio.sleep(self.current_delay())
            try:
                resp = await client.get(js_url, headers=self.build_headers(js_url),
                                         timeout=10.0, follow_redirects=True)
            except httpx.HTTPError as exc:
                log.warning("JS fetch failed %s: %s", js_url, exc)
                return
        self.register_response(resp.status_code)
        if resp.status_code != 200 or len(resp.content) > MAX_PAGE_BYTES:
            return
        body = resp.text
        endpoints = sorted(set(ENDPOINT_RE.findall(body)))[:150]
        secrets = []
        for label, pattern in SECRET_PATTERNS.items():
            for m in pattern.findall(body):
                match_text = m if isinstance(m, str) else m[0]
                secrets.append({"type": label, "match": match_text[:80]})
        if endpoints or secrets:
            self.js_intel.append({
                "js_url": js_url, "source_page": source_page,
                "endpoints": endpoints, "secrets": secrets[:50],
            })
        if secrets:
            log.warning("Potential secret(s) in %s: %s", js_url, ", ".join(s["type"] for s in secrets))

    # ---------- extraction ----------

    def extract_fingerprint(self, soup, headers):
        fp = {}
        gen = soup.find("meta", attrs={"name": re.compile("generator", re.I)})
        if gen and gen.get("content"):
            fp["generator"] = gen["content"]
        lower_headers = {k.lower(): v for k, v in headers.items()}
        for h in INTERESTING_HEADERS:
            if h in lower_headers:
                fp[h] = lower_headers[h]
        if "set-cookie" in lower_headers:
            # Only the first name=value pair per cookie is the cookie name; everything
            # after a ';' is an attribute (Path, Domain, Expires, HttpOnly, SameSite, ...).
            # httpx joins multiple Set-Cookie headers with ", " so split on commas first,
            # falling back to the whole string if there's just one cookie.
            cookie_names = set()
            for chunk in re.split(r",\s*(?=[A-Za-z0-9_\-]+=)", lower_headers["set-cookie"]):
                first_pair = chunk.split(";", 1)[0]
                name = first_pair.split("=", 1)[0].strip()
                if name and name.lower() not in {"path", "domain", "expires", "max-age", "samesite", "secure", "httponly"}:
                    cookie_names.add(name)
            if cookie_names:
                fp["cookies"] = sorted(cookie_names)[:20]
        metas = {}
        for m in soup.find_all("meta"):
            key = m.get("name") or m.get("property")
            if key and m.get("content"):
                metas[key] = m["content"]
        if metas:
            fp["meta"] = metas
        return fp

    def extract(self, soup, url, headers):
        text = soup.get_text(" ", strip=True)
        item = {"url": url, "title": "", "emails": [], "links": [], "forms": [],
                "css": [], "fingerprint": {}, "comments": []}
        if soup.title:
            item["title"] = soup.title.get_text(strip=True)
        if "emails" in self.goals or "all" in self.goals:
            item["emails"] = sorted(set(EMAIL_RE.findall(text)))
        if "links" in self.goals or "all" in self.goals:
            item["links"] = [a.get("href") for a in soup.find_all("a", href=True)][:80]
        if "forms" in self.goals or "all" in self.goals:
            for form in soup.find_all("form"):
                item["forms"].append({
                    "action": form.get("action", ""),
                    "method": form.get("method", "get"),
                    "inputs": [i.get("name") or i.get("id") or i.get("type") for i in form.find_all(["input", "textarea", "select"])],
                })
        if self.css_selector and ("css" in self.goals or "all" in self.goals):
            item["css"] = [el.get_text(" ", strip=True) for el in soup.select(self.css_selector)[:40]]
        if "fingerprint" in self.goals or "all" in self.goals:
            item["fingerprint"] = self.extract_fingerprint(soup, headers)
        if "comments" in self.goals or "all" in self.goals:
            item["comments"] = [c.strip() for c in soup.find_all(string=lambda t: isinstance(t, Comment))
                                 if len(c.strip()) > 3][:50]

        q = urlparse(url).query
        if q:
            for pair in q.split("&"):
                name = pair.split("=", 1)[0]
                if name:
                    self.query_params_seen.add(name)

        self.results.append(item)
        log.info("Got %s title=%r emails=%d", url, item["title"][:60], len(item["emails"]))

    def links_from(self, soup, current):
        found = set()
        for a in soup.find_all("a", href=True):
            link = normalize(urljoin(current, a["href"]), self.keep_query)
            path = urlparse(link).path.lower()
            if link and Path(path).suffix.lower() not in SKIP_EXT:
                found.add(link)
        return found

    def scripts_from(self, soup, current):
        found = set()
        for tag in soup.find_all("script", src=True):
            link = urljoin(current, tag["src"])
            if link.startswith("http"):
                found.add(link)
        return found

    # ---------- passive external recon ----------

    async def run_external_recon(self, client, queue):
        domain = urlparse(self.start_url).netloc.split(":")[0]
        try:
            r = await client.get(CRTSH_URL.format(domain=domain), timeout=20.0)
            if r.status_code == 200 and r.text.strip():
                for entry in r.json():
                    for host in entry.get("name_value", "").split("\n"):
                        host = host.strip().lstrip("*.").lower()
                        if host.endswith(domain):
                            self.external_hosts.add(host)
        except Exception as exc:
            log.warning("crt.sh lookup failed: %s", exc)

        try:
            r = await client.get(WAYBACK_CDX_URL.format(domain=domain), timeout=25.0)
            if r.status_code == 200 and r.text.strip():
                rows = r.json()
                for row in rows[1:]:
                    link = normalize(row[0], self.keep_query)
                    if link:
                        self.external_archived.add(link)
        except Exception as exc:
            log.warning("Wayback CDX lookup failed: %s", exc)

        log.info("External recon: %d cert-transparency hosts, %d archived urls",
                  len(self.external_hosts), len(self.external_archived))

        added = 0
        for link in self.external_archived:
            if len(self.visited) + len(self.frontier) >= self.max_visited:
                break
            if same_scope(link, self.start_url, self.subdomains) and link not in self.queued:
                self.queued.add(link)
                self.frontier[link] = 1
                await queue.put((link, 1))
                added += 1
        if added:
            log.info("Seeded %d archived urls into the crawl queue", added)

    # ---------- crawl ----------

    async def seed_sitemap(self, client, queue):
        if self.max_depth < 1:
            return
        origin = f"{urlparse(self.start_url).scheme}://{urlparse(self.start_url).netloc}"
        for path in ("/sitemap.xml", "/sitemap_index.xml"):
            try:
                r = await client.get(urljoin(origin, path), timeout=8.0, follow_redirects=True)
                if r.status_code != 200:
                    continue
                soup = BeautifulSoup(r.text, "xml") if "xml" in r.headers.get("content-type", "") else BeautifulSoup(r.text, "html.parser")
                for loc in soup.find_all("loc"):
                    link = normalize(loc.get_text(strip=True), self.keep_query)
                    if link and same_scope(link, self.start_url, self.subdomains) and link not in self.queued:
                        self.queued.add(link)
                        self.frontier[link] = 1
                        await queue.put((link, 1))
                log.info("Seeded urls from %s", path)
            except httpx.HTTPError:
                continue

    async def crawl_one(self, client, queue, url, depth):
        url = normalize(url, self.keep_query)
        if not url or url in self.visited or depth > self.max_depth or len(self.visited) >= self.max_visited:
            return
        if not await self.robots_ok(client, url):
            log.info("robots.txt blocked %s", url)
            return
        self.visited.add(url)
        html, headers = await self.fetch(client, url)
        if not html:
            return

        soup = BeautifulSoup(html, "html.parser")
        visible_text = soup.get_text(" ", strip=True)
        if self.render_js and len(visible_text) < JS_RENDER_THRESHOLD:
            rendered = await self.render_with_js(url)
            if rendered:
                soup = BeautifulSoup(rendered, "html.parser")
                log.info("JS-rendered %s (static body was %d chars)", url, len(visible_text))

        self.extract(soup, url, headers)

        if "jsintel" in self.goals or "all" in self.goals:
            for js_url in self.scripts_from(soup, url):
                await self.harvest_js(client, js_url, url)

        if len(self.results) % AUTOSAVE_EVERY == 0:
            self.save_state()

        if depth >= self.max_depth:
            return
        for link in self.links_from(soup, url):
            if same_scope(link, self.start_url, self.subdomains) and link not in self.visited and link not in self.queued:
                self.queued.add(link)
                self.frontier[link] = depth + 1
                self.referer_map.setdefault(link, url)
                await queue.put((link, depth + 1))

    async def worker(self, client, queue):
        while not self.stop.is_set():
            try:
                url, depth = await asyncio.wait_for(queue.get(), timeout=0.4)
            except asyncio.TimeoutError:
                if queue.empty():
                    return
                continue
            self.frontier.pop(url, None)
            try:
                await self.crawl_one(client, queue, url, depth)
            except Exception as exc:
                self.errors += 1
                log.error("Worker: %s", exc)
            finally:
                queue.task_done()

    # ---------- state / resume ----------

    def state_path(self):
        if self.state_file:
            return Path(self.state_file)
        domain = urlparse(self.start_url).netloc.replace(":", "_")
        return Path.cwd() / f"apex_state_{domain}.json"

    def save_state(self):
        path = self.state_path()
        data = {
            "start_url": self.start_url,
            "goals": sorted(self.goals),
            "max_depth": self.max_depth,
            "visited": sorted(self.visited),
            "frontier": self.frontier,
            "results": self.results,
            "query_params_seen": sorted(self.query_params_seen),
            "saved_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            path.write_text(json.dumps(data), encoding="utf-8")
        except OSError as exc:
            log.error("Could not write state file %s: %s", path, exc)

    def load_state(self):
        path = self.state_path()
        if not path.exists():
            log.warning("No state file found at %s, starting fresh", path)
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        self.visited = set(data.get("visited", []))
        self.results = data.get("results", [])
        self.query_params_seen = set(data.get("query_params_seen", []))
        frontier = data.get("frontier", {})
        self.queued = set(self.visited) | set(frontier.keys())
        log.info("Loaded state: %d visited, %d pending, %d results", len(self.visited), len(frontier), len(self.results))
        return frontier

    # ---------- output ----------

    def save(self):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        out = Path.cwd() / f"apex_results_{stamp}"
        json_path = out.with_suffix(".json")
        csv_path = out.with_suffix(".csv")
        json_path.write_text(json.dumps(self.results, indent=2, ensure_ascii=False), encoding="utf-8")
        with csv_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=["url", "title", "emails", "css"])
            writer.writeheader()
            for row in self.results:
                writer.writerow({
                    "url": row["url"],
                    "title": row["title"],
                    "emails": "; ".join(row["emails"]),
                    "css": " | ".join(row["css"]),
                })
        log.info("Wrote %s and %s", json_path, csv_path)

        if any(item.get("forms") for item in self.results):
            p = out.with_name(out.name + "_forms.json")
            p.write_text(json.dumps([{"url": r["url"], "forms": r["forms"]} for r in self.results if r["forms"]],
                                     indent=2, ensure_ascii=False), encoding="utf-8")
            log.info("Wrote %s", p)

        if any(item.get("links") for item in self.results):
            p = out.with_name(out.name + "_links.json")
            p.write_text(json.dumps([{"url": r["url"], "links": r["links"]} for r in self.results if r["links"]],
                                     indent=2, ensure_ascii=False), encoding="utf-8")
            log.info("Wrote %s", p)

        if any(item.get("fingerprint") for item in self.results):
            p = out.with_name(out.name + "_fingerprints.json")
            p.write_text(json.dumps([{"url": r["url"], "fingerprint": r["fingerprint"]} for r in self.results if r["fingerprint"]],
                                     indent=2, ensure_ascii=False), encoding="utf-8")
            log.info("Wrote %s", p)

        if any(item.get("comments") for item in self.results):
            p = out.with_name(out.name + "_comments.json")
            p.write_text(json.dumps([{"url": r["url"], "comments": r["comments"]} for r in self.results if r["comments"]],
                                     indent=2, ensure_ascii=False), encoding="utf-8")
            log.info("Wrote %s", p)

        if self.js_intel:
            p = out.with_name(out.name + "_jsintel.json")
            p.write_text(json.dumps(self.js_intel, indent=2, ensure_ascii=False), encoding="utf-8")
            log.info("Wrote %s (%d JS files with hits)", p, len(self.js_intel))

        if self.robots_paths:
            p = out.with_name(out.name + "_robots_paths.json")
            p.write_text(json.dumps(self.robots_paths, indent=2, ensure_ascii=False), encoding="utf-8")
            log.info("Wrote %s", p)

        if self.external_hosts or self.external_archived:
            p = out.with_name(out.name + "_external_recon.json")
            p.write_text(json.dumps({
                "cert_transparency_hosts": sorted(self.external_hosts),
                "wayback_archived_urls": sorted(self.external_archived),
            }, indent=2, ensure_ascii=False), encoding="utf-8")
            log.info("Wrote %s", p)

        if self.query_params_seen:
            p = out.with_name(out.name + "_params.txt")
            p.write_text("\n".join(sorted(self.query_params_seen)), encoding="utf-8")
            log.info("Wrote %s (%d unique params)", p, len(self.query_params_seen))

        return json_path

    def save_diff(self, old_json_path):
        try:
            old_results = json.loads(Path(old_json_path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.error("Could not read diff-against file %s: %s", old_json_path, exc)
            return
        diff = compute_diff(old_results, self.results)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        diff_path = Path.cwd() / f"apex_diff_{stamp}.json"
        diff_path.write_text(json.dumps(diff, indent=2, ensure_ascii=False), encoding="utf-8")
        log.info("Diff vs %s: +%d pages, -%d pages, +%d emails, +%d forms -> %s",
                  old_json_path, len(diff["added_pages"]), len(diff["removed_pages"]),
                  len(diff["added_emails"]), len(diff["added_forms"]), diff_path)

    # ---------- run ----------

    def _install_signal_handlers(self):
        """SIGTERM (e.g. from `timeout`, systemd, orchestrators) doesn't raise
        KeyboardInterrupt like SIGINT does — without this, a hard kill loses
        all progress since the last autosave. Best-effort: platforms without
        add_signal_handler (e.g. some Windows setups) just skip this."""
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, lambda: self.stop.set())
            except (NotImplementedError, RuntimeError):
                pass

    async def run(self):
        self._install_signal_handlers()
        queue = asyncio.Queue()
        frontier = self.load_state() if self.resume else {}
        if frontier:
            for u, d in frontier.items():
                self.frontier[u] = d
                await queue.put((u, d))
        else:
            self.queued.add(self.start_url)
            self.frontier[self.start_url] = 0
            await queue.put((self.start_url, 0))

        limits = httpx.Limits(max_keepalive_connections=self.concurrency, max_connections=self.concurrency + 2)
        await self.start_browser()
        interrupted = False
        try:
            async with httpx.AsyncClient(http2=False, limits=limits) as client:
                if not frontier:
                    await self.seed_sitemap(client, queue)
                if self.external_recon:
                    await self.run_external_recon(client, queue)
                workers = [asyncio.create_task(self.worker(client, queue)) for _ in range(self.concurrency)]
                join_task = asyncio.create_task(queue.join())
                stop_task = asyncio.create_task(self.stop.wait())
                done, pending = await asyncio.wait({join_task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
                if stop_task in done and not join_task.done():
                    interrupted = True
                    log.warning("Stop signal received mid-crawl — saving partial progress")
                self.stop.set()
                for w in workers:
                    w.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
                for t in (join_task, stop_task):
                    t.cancel()
        except asyncio.CancelledError:
            interrupted = True
            log.info("Cancelled")
        finally:
            await self.stop_browser()

        self.save_state()
        self.save()
        status = "INTERRUPTED (resume with --resume)" if interrupted else "complete"
        log.info("Done [%s] pages=%s errors=%s js_files_scanned=%s", status, len(self.results), self.errors, len(self.js_seen))
        return self.results
