import http.cookiejar
import os
import re
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:5000").rstrip("/")
CSRF_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


class Session:
    def __init__(self):
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
            NoRedirect(),
        )

    def login(self, role):
        prefix = f"SMOKE_{role.upper()}"
        username = os.environ.get(f"{prefix}_USERNAME")
        password = os.environ.get(f"{prefix}_PASSWORD")
        if not username or not password:
            raise SystemExit(f"Set {prefix}_USERNAME and {prefix}_PASSWORD")
        status, _ = self.post("/login", {
            "username": username, "password": password, "csrf_token": self.csrf_token("/login"),
        })
        assert status == 303, f"Login for {role} returned HTTP {status}"
        return self

    def get(self, path):
        return self.request(path)[:2]

    def post(self, path, data):
        return self.request(path, data)[:2]

    def request(self, path, data=None):
        payload = urllib.parse.urlencode(data).encode('utf-8') if data is not None else None
        request = urllib.request.Request(BASE_URL + path, data=payload)
        try:
            with self.opener.open(request, timeout=15) as response:
                return response.status, response.read().decode("utf-8"), response.headers
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode("utf-8"), error.headers

    def csrf_token(self, path):
        status, body = self.get(path)
        assert status == 200, "GET {} returned {}".format(path, status)
        match = CSRF_PATTERN.search(body)
        assert match, "no CSRF token in {}".format(path)
        return match.group(1)
