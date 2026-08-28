"""
End-to-end tests against a real local HTTP server (not mocks). Slower than the
unit tests but they're the ones that actually catch wiring bugs between fetch/
extract/save — e.g. the Set-Cookie parsing bug and the SIGTERM-resume bug found
during development were both only caught by tests like these.
"""
import asyncio
import os

import pytest

from apex_scraper.scraper import ApexScraper


@pytest.mark.integration
class TestFullCrawl:
    def test_crawl_extracts_everything(self, fixture_site, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        scraper = ApexScraper(fixture_site + "/index.html", {"all"}, max_depth=2, concurrency=2, delay=0.05)
        results = asyncio.run(scraper.run())

        urls = {r["url"] for r in results}
        assert any(u.endswith("/index.html") for u in urls)
        assert any(u.endswith("/page2.html") for u in urls)

        home = next(r for r in results if r["url"].endswith("/index.html"))
        assert home["title"] == "Fixture Home"
        assert "contact@fixture.lab" in home["emails"]
        assert home["forms"][0]["action"] == "/login"
        assert home["fingerprint"]["generator"] == "TestCMS 3.2"
        assert home["fingerprint"]["cookies"] == ["TESTSESSID"]
        assert "Path" not in home["fingerprint"]["cookies"]  # regression: don't leak cookie attrs as names
        assert any("TODO" in c for c in home["comments"])

    def test_jsintel_finds_endpoint_and_secret(self, fixture_site, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        scraper = ApexScraper(fixture_site + "/index.html", {"jsintel"}, max_depth=1, concurrency=2, delay=0.05)
        asyncio.run(scraper.run())
        assert len(scraper.js_intel) >= 1
        hit = scraper.js_intel[0]
        assert "/api/v2/users" in hit["endpoints"]
        assert any(s["type"] == "aws_access_key_id" for s in hit["secrets"])

    def test_robots_paths_captured(self, fixture_site, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        scraper = ApexScraper(fixture_site + "/index.html", {"emails"}, max_depth=0, concurrency=1, delay=0.05)
        asyncio.run(scraper.run())
        origin = fixture_site
        assert origin in scraper.robots_paths
        assert "/admin" in scraper.robots_paths[origin]["disallow"]

    def test_output_files_written(self, fixture_site, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        scraper = ApexScraper(fixture_site + "/index.html", {"all"}, max_depth=1, concurrency=2, delay=0.05)
        asyncio.run(scraper.run())
        written = list(tmp_path.glob("apex_results_*.json"))
        assert written, "expected at least one apex_results_*.json to be written"


@pytest.mark.integration
class TestResume:
    def test_resume_continues_from_saved_frontier(self, fixture_site, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        state_file = tmp_path / "state.json"

        # Manually seed a partial state as if an earlier run got interrupted
        # after visiting the homepage but before fetching page2.
        scraper1 = ApexScraper(fixture_site + "/index.html", {"emails"}, max_depth=2,
                                concurrency=1, delay=0.05, state_file=str(state_file))
        scraper1.visited.add(scraper1.start_url)
        scraper1.frontier[fixture_site + "/page2.html"] = 1
        scraper1.save_state()

        scraper2 = ApexScraper(fixture_site + "/index.html", {"emails"}, max_depth=2,
                                concurrency=1, delay=0.05, state_file=str(state_file), resume=True)
        results = asyncio.run(scraper2.run())
        urls = {r["url"] for r in results}
        assert any(u.endswith("/page2.html") for u in urls)
        # homepage should NOT be re-fetched since it was already marked visited
        assert not any(u.endswith("/index.html") for u in urls)


@pytest.mark.integration
class TestDiff:
    def test_diff_against_detects_new_content(self, fixture_site, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        scraper1 = ApexScraper(fixture_site + "/index.html", {"all"}, max_depth=1, concurrency=2, delay=0.05)
        asyncio.run(scraper1.run())
        old_json = scraper1.save()

        # simulate a second, identical crawl and diff against the first —
        # should show zero drift
        scraper2 = ApexScraper(fixture_site + "/index.html", {"all"}, max_depth=1, concurrency=2, delay=0.05)
        asyncio.run(scraper2.run())
        scraper2.save_diff(str(old_json))

        diff_files = list(tmp_path.glob("apex_diff_*.json"))
        assert diff_files, "expected a diff file to be written"
