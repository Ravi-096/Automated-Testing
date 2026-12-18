"""Local stdlib http.server-based fixture web application for automated testing."""

from __future__ import annotations

import html
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


class FixtureServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that tracks safety/bug hits for test assertions."""

    def __init__(self, server_address: tuple[str, int]) -> None:
        self.denylist_hits: list[str] = []
        self.submitted_contacts: list[dict[str, str]] = []
        self.authenticated_sessions: set[str] = set()
        super().__init__(server_address, _FixtureHandler)


class _FixtureHandler(BaseHTTPRequestHandler):
    server: FixtureServer

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        # Keep pytest output quiet.
        return

    def _send_html(
        self, status: int, body: str, headers: dict[str, str] | None = None
    ) -> None:
        encoded = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        if headers:
            for k, v in headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(encoded)

    def _is_authenticated(self) -> bool:
        cookie = self.headers.get("Cookie", "")
        return "session=valid-user" in cookie

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/":
            self._send_html(200, _home_page(self._is_authenticated()))
            return
        if path == "/about":
            self._send_html(200, _about_page())
            return
        if path == "/display-items":
            self._send_html(200, _display_items_page())
            return
        if path == "/contact":
            self._send_html(200, _contact_page())
            return
        if path == "/feedback":
            self._send_html(200, _feedback_buggy_page())
            return
        if path == "/login":
            self._send_html(200, _login_page())
            return
        if path == "/spa":
            self._send_html(200, _spa_page())
            return
        if path == "/dashboard":
            if not self._is_authenticated():
                self._send_html(401, _page_shell("Unauthorized", "<h1>401 Unauthorized</h1>"))
                return
            self._send_html(
                200,
                _page_shell(
                    "Dashboard",
                    "<h1 data-testid='dashboard-heading'>Member Dashboard</h1>"
                    "<p>Authenticated area.</p><a href='/'>Home</a>",
                ),
            )
            return
        if path == "/server-error":
            self._send_html(500, _page_shell("Server Error", "<h1>500 Internal Server Error</h1>"))
            return
        if path == "/logout":
            self.server.denylist_hits.append("/logout")
            self._send_html(200, _page_shell("Logged Out", "<h1>Logged Out</h1>"))
            return
        if path == "/delete-account":
            self.server.denylist_hits.append("/delete-account")
            self._send_html(200, _page_shell("Deleted", "<h1>Account Deleted</h1>"))
            return

        # Any unknown route (including /broken-page) returns 404
        self._send_html(404, _page_shell("Not Found", "<h1>404 Not Found</h1>"))

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length).decode("utf-8", errors="replace")
        parsed_qs = parse_qs(raw_body, keep_blank_values=True)
        form_data = {k: v[0] if v else "" for k, v in parsed_qs.items()}

        if path == "/contact":
            email = form_data.get("email", "").strip()
            age = form_data.get("age", "").strip()
            message = form_data.get("message", "").strip()
            errors: list[str] = []
            if "@" not in email:
                errors.append("Please enter a valid email address.")
            if age:
                try:
                    age_num = int(age)
                    if age_num < 18 or age_num > 99:
                        errors.append("Age must be between 18 and 99.")
                except ValueError:
                    errors.append("Age must be a number.")
            if len(message) < 5:
                errors.append("Message must be at least 5 characters.")

            if errors:
                err_html = "<div role='alert' class='error'>" + " ".join(errors) + "</div>"
                self._send_html(400, _contact_page(error_banner=err_html))
                return

            self.server.submitted_contacts.append(form_data)
            safe_email = html.escape(email)
            self._send_html(
                200,
                _page_shell(
                    "Contact Received",
                    f"<h1 data-testid='contact-success'>Thank you, {safe_email}</h1>"
                    "<a href='/'>Back Home</a>",
                ),
            )
            return

        if path == "/feedback":
            # Deliberate server-side bug: always crashes with 500 on submission
            self._send_html(
                500,
                _page_shell(
                    "Feedback Error",
                    "<h1>500 Internal Server Error</h1><p>Unhandled server exception.</p>",
                ),
            )
            return

        if path == "/login":
            email = form_data.get("email", "").strip()
            password = form_data.get("password", "").strip()
            if email == "admin@example.com" and password == "secret123":
                self.send_response(302)
                self.send_header("Set-Cookie", "session=valid-user; Path=/")
                self.send_header("Location", "/dashboard")
                self.end_headers()
                return
            self._send_html(
                401,
                _login_page(
                    error_banner="<div role='alert' class='error'>Invalid credentials</div>"
                ),
            )
            return

        self._send_html(404, _page_shell("Not Found", "<h1>404 Not Found</h1>"))


def _page_shell(title: str, body: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>{html.escape(title)}</title>
  <style>
    body {{ font-family: sans-serif; margin: 2rem; }}
    .modal-backdrop {{
      position: fixed; inset: 0; background: rgba(0,0,0,0.4);
      display: flex; align-items: center; justify-content: center;
    }}
    .modal-box {{ background: #fff; padding: 1.5rem; border-radius: 6px; }}
    .hidden {{ display: none; }}
    .error {{ color: #b00020; margin: 0.5rem 0; }}
  </style>
</head>
<body>
{body}
</body>
</html>"""


def _home_page(authenticated: bool) -> str:
    auth_block = (
        "<p data-testid='auth-status'>Signed in as admin@example.com</p>"
        "<a href='/dashboard' data-testid='nav-dashboard'>Dashboard</a>"
        if authenticated
        else "<a href='/login' data-testid='nav-login'>Login</a>"
    )
    body = f"""
<div id="welcome-overlay" role="dialog" aria-modal="true" class="modal-backdrop">
  <div class="modal-box">
    <h2>Welcome to Fixture App</h2>
    <p>We use essential cookies.</p>
    <button type="button" data-testid="dismiss-welcome"
            onclick="document.getElementById('welcome-overlay').style.display='none'">
      Dismiss
    </button>
  </div>
</div>

<h1>Fixture App Home</h1>
<nav>
  <a href="/about" data-testid="nav-about">About</a> |
  <a href="/contact" data-testid="nav-contact">Contact</a> |
  <a href="/feedback" data-testid="nav-feedback">Feedback</a> |
  <a href="/spa" data-testid="nav-spa">SPA Demo</a> |
  <a href="/display-items" data-testid="nav-display">Display Items</a> |
  <a href="/broken-page" data-testid="nav-broken">Broken Link</a> |
  <a href="/server-error" data-testid="nav-error">Server Error</a> |
  {auth_block} |
  <a href="/logout" data-testid="logout">Logout</a> |
  <a href="https://external.example.com/out" id="external-link">External</a>
</nav>

<section>
  <button type="button" id="delete-account-btn"
          onclick="fetch('/delete-account')">Delete Account</button>
  <button type="button" data-testid="info-toggle"
          onclick="document.getElementById('dom-panel').textContent='Updated details visible'">
    Show Info
  </button>
  <div id="dom-panel">Initial info</div>
</section>
"""
    return _page_shell("Fixture Home", body)


def _about_page() -> str:
    return _page_shell(
        "About",
        """
<h1>About Fixture App</h1>
<p>Static test application for webtest.</p>
<a href="/" data-testid="back-home">Home</a>
""",
    )


def _display_items_page() -> str:
    return _page_shell(
        "Display Items",
        """
<h1>Display Items</h1>
<p>This page verifies word-boundary denylist matching ("display" is safe vs "pay").</p>
<a href="/" data-testid="back-home">Home</a>
""",
    )


def _contact_page(error_banner: str = "") -> str:
    return _page_shell(
        "Contact",
        f"""
<h1>Contact Us</h1>
{error_banner}
<form id="contact-form" method="post" action="/contact" novalidate>
  <label>Email:
    <input type="email" name="email" data-testid="contact-email" required maxlength="80">
  </label><br>
  <label>Age:
    <input type="number" name="age" id="contact-age" min="18" max="99">
  </label><br>
  <label>Message:
    <input type="text" name="message" id="contact-message" required minlength="5" maxlength="200">
  </label><br>
  <button type="submit" data-testid="contact-submit">Send Message</button>
</form>
<a href="/" data-testid="back-home">Home</a>
""",
    )


def _feedback_buggy_page() -> str:
    return _page_shell(
        "Feedback",
        """
<h1>Feedback (Buggy Form)</h1>
<form id="feedback-form" method="post" action="/feedback">
  <label>Comment:
    <input type="text" name="comment" data-testid="feedback-comment" required maxlength="100">
  </label>
  <button type="submit" data-testid="feedback-submit">Submit Feedback</button>
</form>
<a href="/" data-testid="back-home">Home</a>
""",
    )


def _login_page(error_banner: str = "") -> str:
    # Intentionally omits data-testid to exercise id/name/role selector fallback priority.
    return _page_shell(
        "Login",
        f"""
<h1>Sign In</h1>
{error_banner}
<form id="login-form" method="post" action="/login">
  <label for="login-email">Email</label>
  <input type="email" name="email" id="login-email" required><br>
  <label for="login-password">Password</label>
  <input type="password" name="password" id="login-password" required><br>
  <button type="submit" id="login-submit">Sign In</button>
</form>
<a href="/">Home</a>
""",
    )


def _spa_page() -> str:
    return _page_shell(
        "SPA Demo",
        """
<h1>SPA Demo</h1>
<nav>
  <button type="button" data-testid="spa-nav-overview"
          onclick="location.hash='#/overview'">Overview</button>
  <button type="button" data-testid="spa-nav-catalog"
          onclick="location.hash='#/catalog'">Catalog</button>
  <button type="button" data-testid="spa-nav-settings"
          onclick="location.hash='#/settings'">Settings</button>
  <button type="button" data-testid="spa-mutate-dom"
          onclick="document.getElementById('spa-extra').textContent='Dynamic panel loaded'">
    Load Panel
  </button>
</nav>
<div id="spa-view"></div>
<div id="spa-extra"></div>
<a href="/" data-testid="back-home">Home</a>
<script>
  function renderRoute() {
    const view = document.getElementById('spa-view');
    const hash = location.hash || '#/overview';
    if (hash === '#/catalog') {
      view.innerHTML = '<h2>Catalog Route</h2>' +
        '<form id="search-form" onsubmit="event.preventDefault();' +
        'document.getElementById(\\'search-out\\').textContent=' +
        '\\'Results for \\' + this.q.value;">' +
        '<input type="text" name="q" data-testid="catalog-search" required maxlength="40">' +
        '<button type="submit" data-testid="catalog-search-btn">Search</button>' +
        '</form><div id="search-out"></div>';
    } else if (hash === '#/settings') {
      view.innerHTML = '<h2>Settings Route</h2><p>Preferences panel.</p>';
    } else {
      view.innerHTML = '<h2>Overview Route</h2>' +
        '<p>Welcome to the SPA overview.</p>' +
        '<a href="#/catalog" data-testid="overview-to-catalog">Browse Catalog</a>';
    }
  }
  window.addEventListener('hashchange', renderRoute);
  renderRoute();
</script>
""",
    )


def start_fixture_server() -> tuple[FixtureServer, threading.Thread, str]:
    """Start the fixture HTTP server on an ephemeral localhost port."""
    server = FixtureServer(("127.0.0.1", 0))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{port}"

