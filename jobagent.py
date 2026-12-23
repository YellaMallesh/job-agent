"""Read-only public ATS client and JSON command line."""
import argparse
import json
import random
import ssl
import tempfile
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from discovery import BOARDS, assess, decimal_years, deduplicate, endpoint, normalize


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def delay(header, attempt):
    if not header:
        return 2**attempt + random.random()
    try:
        seconds = int(header) if header.isdigit() else parsedate_to_datetime(header).timestamp() - time.time()
        return max(0, seconds) if seconds <= 30 else None
    except (ValueError, TypeError, OverflowError):
        return None


def fetch(url, headers, retries, timeout):
    opener = build_opener(NoRedirect)
    for attempt in range(1 + min(2, max(0, retries))):
        try:
            with opener.open(Request(url, headers=headers), timeout=timeout) as response:
                if response.status != 200:
                    return response.status, None, {}
                body = response.read()
                validators = {}
                for key, field in [("ETag", "If-None-Match"), ("Last-Modified", "If-Modified-Since")]:
                    if response.headers.get(key):
                        validators[field] = response.headers[key]
                return 200, body, validators
        except HTTPError as exc:
            with exc:
                status = exc.code
                if status not in {429, 500, 502, 503, 504}:
                    return status, None, {}
                try:
                    preview = exc.read(8192).lower()
                except (OSError, HTTPException):
                    return status, None, {}
                if exc.headers.get("cf-mitigated") or any(
                        marker in preview for marker in (b"captcha", b"access denied", b"sign in")):
                    return status, None, {}
                wait = delay(exc.headers.get("Retry-After"), attempt)
        except (OSError, HTTPException) as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, ssl.SSLError):
                return "TLS failure", None, {}
            if "Tunnel connection failed" in str(reason):
                return "proxy rejected connection", None, {}
            status = "timeout" if isinstance(reason, TimeoutError) else "network"
            wait = delay(None, attempt)
        if attempt >= min(2, retries) or wait is None:
            return status, None, {}
        time.sleep(wait)


def discover(source, board, *, employer=None, cache=None, ttl=3600, retries=2, timeout=15):
    url = endpoint(source, board)
    path = Path(cache) / source / (board + ".json") if cache else None

    def parse(record):
        stamp = datetime.fromtimestamp(record["time"], timezone.utc).isoformat()
        return deduplicate(normalize(source, board, record["payload"], stamp, employer))

    saved, jobs, headers = None, [], {}
    if path and path.exists():
        try:
            record = json.loads(path.read_text())
            if type(record["time"]) not in (float, int) or record["time"] > time.time():
                raise ValueError("invalid cache time")
            jobs = parse(record)
            headers = {k: string for k, string in record["headers"].items()
                       if k in {"If-None-Match", "If-Modified-Since"} and isinstance(string, str)
                       and string.isascii() and string.isprintable() and string}
            saved = record
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError, OSError):
            jobs = []
    if saved and 0 <= time.time() - saved["time"] < ttl:
        return dict(state="cached", http=None, jobs=jobs)

    status, body, validators = fetch(url, headers, retries, timeout)
    error = None
    if status == 304 and saved and headers:
        record = dict(saved, time=time.time())
        jobs = parse(record)
    elif status == 200:
        try:
            record = dict(time=time.time(), payload=json.loads(body), headers=validators)
            jobs = parse(record)
        except (ValueError, TypeError, RecursionError):
            error = "invalid board response"
    else:
        error = f"HTTP {status}" if isinstance(status, int) else status
    if error:
        for job in jobs:
            job["stale"] = True
        denied = status in {401, 403, 407}
        return dict(state="stale" if saved and not denied else "unavailable",
                    http=status, error=error, jobs=[] if denied else jobs)
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as out:
            json.dump(record, out)
        Path(out.name).replace(path)
    return dict(state="fresh", http=status, jobs=jobs)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=BOARDS)
    parser.add_argument("board")
    parser.add_argument("--employer")
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "jobagent")
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--ttl", type=int, default=3600)
    parser.add_argument("--retries", type=int, choices=range(3), default=2)
    parser.add_argument("--role")
    parser.add_argument("--location")
    parser.add_argument("--years", type=decimal_years)
    args = parser.parse_args(argv)
    try:
        result = discover(args.source, args.board, employer=args.employer,
                          cache=None if args.no_cache else args.cache,
                          ttl=args.ttl, retries=args.retries)
    except (ValueError, OSError):
        result = dict(state="unavailable", error="invalid board or local cache error", jobs=[])
    for job in result["jobs"]:
        job["filter"] = assess(job, args.role, args.location, args.years)
    print(json.dumps(result))
    return int("error" in result)


if __name__ == "__main__":
    raise SystemExit(main())
