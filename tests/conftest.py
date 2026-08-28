import http.server
import threading
import tempfile
import os
import pytest


@pytest.fixture
def fixture_site(tmp_path):
    """Writes a small fixture site to disk and serves it over a background
    HTTP thread on 127.0.0.1. Yields the base URL. Torn down automatically."""
    site_dir = tmp_path / "site"
    site_dir.mkdir()

    (site_dir / "robots.txt").write_text(
        "User-agent: *\nDisallow: /admin\nDisallow: /private/\nAllow: /public\n"
    )
    (site_dir / "index.html").write_text("""<!DOCTYPE html>
<html><head><title>Fixture Home</title>
<meta name="generator" content="TestCMS 3.2"></head>
<body>
<!-- TODO: remove debug endpoint before launch -->
<p>Contact us at contact@fixture.lab</p>
<a href="/page2.html">Page 2</a>
<form action="/login" method="post">
  <input name="username" type="text">
  <input name="password" type="password">
</form>
<script src="/app.js"></script>
</body></html>""")
    (site_dir / "page2.html").write_text(
        "<html><head><title>Page 2</title></head><body><p>Nothing much here.</p></body></html>"
    )
    (site_dir / "app.js").write_text(
        '// internal config\nconst apiBase = "/api/v2/users";\n'
        'const awsKey = "AKIAABCDEFGHIJKLMNOP";\nfetch(apiBase);'
    )

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(site_dir), **kwargs)

        def end_headers(self):
            if self.path in ("/", "/index.html"):
                self.send_header("Set-Cookie", "TESTSESSID=abc123; Path=/; HttpOnly")
                self.send_header("Server", "TestServer/1.0")
            super().end_headers()

        def log_message(self, format, *args):
            pass  # keep test output quiet

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    yield f"http://127.0.0.1:{port}"

    server.shutdown()
    server.server_close()
