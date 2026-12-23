"""HTTP requests with backoff and retry (shared by Graph and Google)."""
import json
import time

import requests

UA = "calsync/1.0"
RETRY_STATUS = {429, 500, 502, 503, 504}


class HttpError(Exception):
    def __init__(self, status, text, url):
        self.status = status
        self.text = text
        self.reason = self.code = self.message = self.domain = None
        self.reasons = []
        self.domains = []
        try:
            body = json.loads(text)
        except (ValueError, TypeError):
            body = None
        error = body.get("error") if isinstance(body, dict) else None
        if isinstance(error, dict):
            entries = error.get("errors", [])
            for entry in entries if isinstance(entries, list) else []:
                if isinstance(entry, dict) and isinstance(entry.get("reason"), str):
                    self.reasons.append(entry["reason"])
                    self.domains.append(entry.get("domain") if isinstance(entry.get("domain"), str) else None)
            if self.reasons:
                self.reason, self.domain = self.reasons[0], self.domains[0]
            if isinstance(error.get("code"), str):
                self.code = error["code"]
            if isinstance(error.get("message"), str):
                self.message = error["message"]
        elif isinstance(error, str):
            self.code = error
            if isinstance(body.get("error_description"), str):
                self.message = body["error_description"]
        labels = [f"{domain}/{reason}" if domain else reason
                  for reason, domain in zip(self.reasons, self.domains)]
        if self.code and self.code not in labels:
            labels.append(self.code)
        detail = ": ".join(filter(None, [", ".join(labels), self.message]))
        if not detail:
            detail = text[:1000]
        super().__init__(f"HTTP {status} {detail} ({url.split('?')[0]})")


def _is_rate_limited_403(resp):
    if resp.status_code != 403:
        return False
    try:
        body = resp.json()
        error = body.get("error") if isinstance(body, dict) else None
        errors = error.get("errors", []) if isinstance(error, dict) else []
    except ValueError:
        return False
    return isinstance(errors, list) and any(
        isinstance(e, dict) and e.get("reason") in ("rateLimitExceeded", "userRateLimitExceeded")
        for e in errors)


def request(session, method, url, *, ok=(200,), tries=6, sleep=time.sleep, **kw):
    """Return the Response; raise HttpError if the status code is not in ok.
    429 / 5xx / Google rate-limit 403 are retried with backoff."""
    kw.setdefault("timeout", 60)
    headers = kw.pop("headers", None) or {}
    headers.setdefault("User-Agent", UA)
    delay = 2
    for attempt in range(tries):
        try:
            resp = session.request(method, url, headers=headers, **kw)
        except requests.RequestException as e:
            if attempt == tries - 1:
                raise HttpError(0, str(e), url)
            sleep(delay)
            delay = min(delay * 2, 60)
            continue
        if resp.status_code in ok:
            return resp
        if (resp.status_code in RETRY_STATUS or _is_rate_limited_403(resp)) and attempt < tries - 1:
            retry_after = resp.headers.get("Retry-After", "")
            sleep(int(retry_after) if retry_after.isdigit() else delay)
            delay = min(delay * 2, 60)
            continue
        raise HttpError(resp.status_code, resp.text, url)
    raise AssertionError("unreachable")
