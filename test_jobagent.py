import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from urllib.error import HTTPError

from discovery import assess, deduplicate, normalize
from jobagent import discover, main

URL = "https://example.test/job/1"
GH = dict(id=1, absolute_url=URL, title="AI Engineer", location={"name": "Remote - US"},
          content="Minimum of 3 years of experience", requisition_id="R1")
LEVER = dict(id="L", text="AI Engineer", hostedUrl=URL, categories={"location": "Remote"})
ASHBY = dict(id="A", title="AI Engineer", jobUrl=URL, isRemote=True)


def jobs(*rows):
    return normalize("greenhouse", "demo", {"jobs": rows and list(rows) or []}, "now")


class Schema(unittest.TestCase):
    def test_malformed(self):
        for row in [None, {}, dict(GH, id=[]), dict(GH, absolute_url="file:///a")]:
            with self.assertRaises(ValueError):
                jobs(row)

    def test_distinct(self):
        self.assertEqual(len(deduplicate(jobs(GH, GH, dict(GH, requisition_id="R2")))), 2)

    def test_mirror(self):
        rows = normalize("lever", "demo", [LEVER], "now")
        rows += normalize("ashby", "demo", {"jobs": [ASHBY]}, "now")
        self.assertEqual(len(deduplicate(rows)[0]["provenance"]), 2)
        self.assertEqual(deduplicate(rows), deduplicate(reversed(rows)))

    def test_fallback(self):
        a, b = jobs(dict(GH, id=None), dict(GH, id=None, absolute_url=URL+"/?utm_medium=x"))
        self.assertEqual(a["id"], b["id"])

    def test_filters(self):
        job = jobs(GH)[0]
        self.assertEqual(assess(job, "AI", "US", 3), "match")
        self.assertEqual(assess(job, location="CA"), "exclude")
        self.assertEqual(assess(job, years=2), "exclude")
        self.assertEqual(assess(job, role="QA"), "exclude")
        self.assertEqual(assess(job, location="Canada"), "review")

    def test_unknown(self):
        job = normalize("ashby", "demo", {"jobs": [ASHBY]}, "now")[0]
        self.assertEqual(assess(job, location="US", years=5), "review")

    def test_closed(self):
        self.assertEqual(assess(jobs(dict(GH, status="closed"))[0]), "exclude")


class Response(io.BytesIO):
    status = 200
    headers = {"ETag": "v1"}


def ok():
    return Response(json.dumps({"jobs": [GH]}).encode())


def error(code, body=b"", **headers):
    return HTTPError(URL, code, "error", headers, io.BytesIO(body))


class Client(unittest.TestCase):
    def setUp(self):
        self.cache = self.enterContext(tempfile.TemporaryDirectory())
        self.open = self.enterContext(patch("urllib.request.OpenerDirector.open"))
        self.sleep = self.enterContext(patch("jobagent.time.sleep"))

    def run_board(self, *events, ttl=0, **kwargs):
        self.open.side_effect = events
        return discover("greenhouse", "demo", cache=self.cache, ttl=ttl, **kwargs)

    def test_stop(self):
        for code in (301, 401, 403, 404, 407):
            result = self.run_board(error(code))
            self.assertEqual(result["state"], "unavailable")
            self.assertEqual(result["http"], code)
        self.sleep.assert_not_called()

    def test_captcha(self):
        self.assertEqual(self.run_board(error(503, b"CAPTCHA"))["http"], 503)

    def test_retry_after(self):
        result = self.run_board(error(429, **{"Retry-After": "4"}), ok())
        self.sleep.assert_called_once_with(4)
        self.assertEqual(result["state"], "fresh")

    def test_long_delay(self):
        self.assertEqual(self.run_board(error(429, **{"Retry-After": "90"}))["http"], 429)

    def test_budget(self):
        result = self.run_board(*(error(500) for _ in range(3)), retries=10)
        self.assertEqual(result["http"], 500)
        self.assertEqual(self.sleep.call_count, 2)

    def test_timeout(self):
        result = self.run_board(TimeoutError(), retries=0)
        self.assertEqual(result["error"], "timeout")
        self.assertEqual(self.open.call_args.kwargs["timeout"], 15)

    def test_cache(self):
        self.run_board(ok())
        self.assertEqual(self.run_board(ttl=60)["state"], "cached")
        self.assertEqual(self.run_board(error(304))["state"], "fresh")
        self.assertEqual(self.open.call_args.args[0].get_header("If-none-match"), "v1")

    def test_stale(self):
        self.run_board(ok())
        for event in (Response(b"bad"), Response(b"{}"), error(404)):
            result = self.run_board(event)
            self.assertEqual(result["state"], "stale")
            self.assertEqual(result["jobs"][0]["observed_status"], "listed")
        self.assertEqual(self.run_board(error(403))["jobs"], [])

    def test_cli(self):
        self.open.side_effect = [ok()]
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["greenhouse", "demo", "--no-cache", "--role", "AI"]), 0)
        self.assertEqual(json.loads(output.getvalue())["jobs"][0]["filter"], "match")

class AliasTests(unittest.TestCase):
    def test_missing_requisition(self):
        mirror = normalize("lever", "demo", [LEVER], "now")
        self.assertEqual(len(deduplicate(jobs(GH) + mirror)), 1)
        conflict = jobs(GH, dict(GH, requisition_id="R2"))
        self.assertEqual(len(deduplicate(conflict + mirror)), 3)
