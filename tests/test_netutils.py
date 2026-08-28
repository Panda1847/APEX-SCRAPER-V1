from apex_scraper.netutils import normalize, same_scope, compute_diff, parse_robots_paths


class TestNormalize:
    def test_lowercases_host_preserves_path_case(self):
        assert normalize("HTTP://Example.com/Path?a=1") == "http://example.com/Path?a=1"

    def test_drop_query(self):
        assert normalize("https://x.com/p?a=1&b=2", keep_query=False) == "https://x.com/p"

    def test_rejects_non_http_scheme(self):
        assert normalize("ftp://x.com/file") == ""

    def test_rejects_missing_host(self):
        assert normalize("not a url") == ""

    def test_defaults_missing_path_to_slash(self):
        assert normalize("https://x.com") == "https://x.com/"


class TestSameScope:
    def test_exact_match(self):
        assert same_scope("https://api.example.com/x", "https://api.example.com/", False) is True

    def test_subdomain_allowed_when_enabled(self):
        assert same_scope("https://sub.api.example.com/x", "https://api.example.com/", True) is True

    def test_subdomain_blocked_when_disabled(self):
        assert same_scope("https://sub.api.example.com/x", "https://api.example.com/", False) is False

    def test_never_climbs_to_parent_domain(self):
        # regression test: original buggy logic allowed this
        assert same_scope("https://example.com/x", "https://api.example.com/", True) is False

    def test_never_jumps_to_sibling_subdomain(self):
        # regression test: original buggy logic allowed this
        assert same_scope("https://other.example.com/x", "https://api.example.com/", True) is False


class TestRobotsPathParsing:
    def test_parses_disallow_and_allow(self):
        raw = "User-agent: *\nDisallow: /admin\nDisallow: /private/\nAllow: /public\n"
        result = parse_robots_paths(raw)
        assert result["disallow"] == ["/admin", "/private/"]
        assert result["allow"] == ["/public"]

    def test_empty_input(self):
        assert parse_robots_paths("") == {"disallow": [], "allow": []}


class TestComputeDiff:
    def test_detects_new_page_email_and_form(self):
        old = [{"url": "https://t/a", "emails": ["a@t.com"], "forms": []}]
        new = [
            {"url": "https://t/a", "emails": ["a@t.com"], "forms": []},
            {"url": "https://t/b", "emails": ["b@t.com"],
             "forms": [{"action": "/login", "method": "post", "inputs": ["user", "pass"]}]},
        ]
        diff = compute_diff(old, new)
        assert diff["added_pages"] == ["https://t/b"]
        assert diff["added_emails"] == ["b@t.com"]
        assert len(diff["added_forms"]) == 1

    def test_detects_removed_page(self):
        old = [{"url": "https://t/a", "emails": [], "forms": []},
               {"url": "https://t/b", "emails": [], "forms": []}]
        new = [{"url": "https://t/a", "emails": [], "forms": []}]
        diff = compute_diff(old, new)
        assert diff["removed_pages"] == ["https://t/b"]

    def test_no_changes(self):
        data = [{"url": "https://t/a", "emails": ["a@t.com"], "forms": []}]
        diff = compute_diff(data, data)
        assert diff["added_pages"] == []
        assert diff["removed_pages"] == []
        assert diff["added_emails"] == []
