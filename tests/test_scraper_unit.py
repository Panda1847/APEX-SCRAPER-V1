import pytest
from bs4 import BeautifulSoup

from apex_scraper.scraper import ApexScraper
from apex_scraper.constants import STEALTH_USER_AGENTS, DEFAULT_UA


def make_scraper(**kwargs):
    defaults = dict(start_url="https://x.test/", goals={"emails"})
    defaults.update(kwargs)
    return ApexScraper(**defaults)


class TestUserAgentSelection:
    def test_default_is_plain_crawler_ua(self):
        s = make_scraper()
        assert s.user_agent == DEFAULT_UA

    def test_stealth_picks_from_realistic_pool(self):
        s = make_scraper(stealth=True)
        assert s.user_agent in STEALTH_USER_AGENTS

    def test_explicit_override_wins_over_stealth(self):
        s = make_scraper(stealth=True, user_agent="Custom/1.0")
        assert s.user_agent == "Custom/1.0"

    def test_stealth_widens_jitter(self):
        assert make_scraper(stealth=True).jitter_frac == 0.4
        assert make_scraper(stealth=False).jitter_frac == 0.15


class TestHeaderBuilding:
    def test_fake_referer_on_start_url_only(self):
        s = make_scraper(stealth=True)
        headers = s.build_headers(s.start_url)
        assert headers["Referer"] == "https://www.google.com/"

    def test_no_fake_referer_without_flag(self):
        s = make_scraper(stealth=False)
        headers = s.build_headers(s.start_url)
        assert "Referer" not in headers

    def test_referer_map_takes_priority_over_fake_referer(self):
        s = make_scraper(stealth=True)
        s.referer_map["https://x.test/page2"] = "https://x.test/"
        headers = s.build_headers("https://x.test/page2")
        assert headers["Referer"] == "https://x.test/"


class TestAdaptiveBackoff:
    def test_starts_at_zero(self):
        s = make_scraper(delay=1.0)
        assert s.block_score == 0.0
        base = s.current_delay()
        assert 1.0 <= base <= 1.0 * 1.15

    def test_grows_on_block_like_statuses(self):
        s = make_scraper(delay=1.0)
        for _ in range(3):
            s.register_response(429)
        assert s.block_score == 3.0
        assert s.current_delay() > 1.0 * 3

    def test_decays_on_sustained_success(self):
        s = make_scraper(delay=1.0)
        for _ in range(3):
            s.register_response(429)
        for _ in range(50):
            s.register_response(200)
        assert s.block_score == 0.0

    def test_bounded_backoff(self):
        s = make_scraper()
        for _ in range(50):
            s.register_response(403)
        assert s.block_score <= 6.0


class TestCookieFingerprinting:
    def test_extracts_cookie_name_ignores_attributes(self):
        s = make_scraper(goals={"fingerprint"})
        soup = BeautifulSoup("<html><head></head><body></body></html>", "html.parser")
        fp = s.extract_fingerprint(soup, {"Set-Cookie": "TESTSESSID=abc123; Path=/; HttpOnly"})
        assert fp["cookies"] == ["TESTSESSID"]

    def test_multiple_cookies_split_correctly(self):
        s = make_scraper(goals={"fingerprint"})
        soup = BeautifulSoup("<html></html>", "html.parser")
        header = "a=1; Path=/, b=2; Path=/; Secure, JSESSIONID=xyz; HttpOnly"
        fp = s.extract_fingerprint(soup, {"Set-Cookie": header})
        assert set(fp["cookies"]) == {"a", "b", "JSESSIONID"}

    def test_captures_generator_meta_tag(self):
        s = make_scraper(goals={"fingerprint"})
        soup = BeautifulSoup('<html><head><meta name="generator" content="TestCMS 3.2"></head></html>', "html.parser")
        fp = s.extract_fingerprint(soup, {})
        assert fp["generator"] == "TestCMS 3.2"

    def test_captures_interesting_headers(self):
        s = make_scraper(goals={"fingerprint"})
        soup = BeautifulSoup("<html></html>", "html.parser")
        fp = s.extract_fingerprint(soup, {"Server": "nginx/1.20", "X-Powered-By": "PHP/8.1"})
        assert fp["server"] == "nginx/1.20"
        assert fp["x-powered-by"] == "PHP/8.1"


class TestLinkAndScriptDiscovery:
    def test_links_from_skips_binary_extensions(self):
        s = make_scraper()
        soup = BeautifulSoup(
            '<a href="/page.html">p</a><a href="/doc.PDF">d</a><a href="/img.png">i</a>', "html.parser")
        found = s.links_from(soup, "https://x.test/")
        assert "https://x.test/page.html" in found
        assert not any(u.endswith((".PDF", ".pdf", ".png")) for u in found)

    def test_scripts_from_collects_absolute_js_urls(self):
        s = make_scraper()
        soup = BeautifulSoup('<script src="/app.js"></script><script src="https://cdn.test/lib.js"></script>', "html.parser")
        found = s.scripts_from(soup, "https://x.test/")
        assert "https://x.test/app.js" in found
        assert "https://cdn.test/lib.js" in found
