from apex_scraper.constants import ENDPOINT_RE, SECRET_PATTERNS, EMAIL_RE


class TestEndpointRegex:
    def test_finds_quoted_paths_in_js(self):
        js = 'fetch("/api/v2/users"); var x = "/static/app.js"; call("/internal/admin/reset")'
        found = sorted(set(ENDPOINT_RE.findall(js)))
        assert "/api/v2/users" in found
        assert "/internal/admin/reset" in found
        assert "/static/app.js" in found


class TestSecretPatterns:
    def test_detects_aws_access_key(self):
        assert SECRET_PATTERNS["aws_access_key_id"].search('const key = "AKIAABCDEFGHIJKLMNOP";')

    def test_detects_google_api_key(self):
        sample = 'const gkey = "AIzaSyD-9tSrke72PouQMnMX-a7eZSW0jkFMBWY";'
        assert SECRET_PATTERNS["google_api_key"].search(sample)

    def test_detects_slack_token(self):
        assert SECRET_PATTERNS["slack_token"].search('const t = "xoxb-1234567890-abcdefghij";')

    def test_detects_jwt(self):
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dGVzdHNpZ25hdHVyZQ"
        assert SECRET_PATTERNS["jwt"].search(jwt)

    def test_clean_js_has_no_false_positives(self):
        clean_js = 'function add(a, b) { return a + b; } const x = document.getElementById("foo");'
        for label, pattern in SECRET_PATTERNS.items():
            assert not pattern.search(clean_js), f"false positive on {label}"


class TestEmailRegex:
    def test_finds_standard_email(self):
        assert EMAIL_RE.findall("contact us at hello@example.com today") == ["hello@example.com"]

    def test_finds_multiple_emails(self):
        text = "reach a@x.com or b@y.co.uk for help"
        found = EMAIL_RE.findall(text)
        assert "a@x.com" in found
        assert "b@y.co.uk" in found
