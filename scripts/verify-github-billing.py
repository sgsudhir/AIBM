#!/usr/bin/env python3
import os
import sys
from urllib import error, parse, request

MAX_RESPONSE_BYTES = 4 * 1024 * 1024


def http_error_code(http_status: int | None) -> str:
    if http_status == 401:
        return "UNAUTHORIZED"
    if http_status == 403:
        return "FORBIDDEN"
    if http_status == 404:
        return "NOT_FOUND"
    if http_status == 429:
        return "RATE_LIMITED"
    if http_status is not None and 500 <= http_status <= 599:
        return "GITHUB_5XX"
    return "GITHUB_ERROR"


def main() -> int:
    username = os.environ.get("AIBM_GITHUB_USERNAME", "").strip()
    pat = os.environ.get("AIBM_GITHUB_PAT", "")
    if not username or not pat:
        print(
            "NOT_CONFIGURED: set AIBM_GITHUB_USERNAME and "
            "AIBM_GITHUB_PAT for an account-specific verification.",
            file=sys.stderr,
        )
        return 2

    base_url = os.environ.get("AIBM_GITHUB_API_BASE_URL", "https://api.github.com").rstrip("/")
    url = f"{base_url}/users/{parse.quote(username, safe='')}/settings/billing/ai_credit/usage"
    req = request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {pat}",
            "X-GitHub-Api-Version": os.environ.get(
                "AIBM_GITHUB_API_VERSION",
                "2026-03-10",
            ),
            "User-Agent": "AIBM-verifier",
        },
        method="GET",
    )
    try:
        with request.urlopen(req, timeout=20) as response:
            http_status = int(response.status)
            response.read(MAX_RESPONSE_BYTES + 1)
    except error.HTTPError as exc:
        http_status = exc.code
        exc.read(MAX_RESPONSE_BYTES + 1)
    except error.URLError:
        print("DISCONNECTED: NETWORK_ERROR")
        return 1
    except TimeoutError:
        print("DISCONNECTED: NETWORK_TIMEOUT")
        return 1
    if http_status is not None and 200 <= http_status < 300:
        print("CONNECTED: personal AI-credit usage endpoint accepted the credentials.")
        return 0
    print(f"UNAVAILABLE: HTTP {http_status or 'unknown'}, error={http_error_code(http_status)}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
