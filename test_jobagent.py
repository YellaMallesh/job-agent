import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from discovery import assess, deduplicate, normalize, reconcile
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
        self.assertEqual(assess(job, location="Canada"), "exclude")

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
            self.assertEqual(assess(result["jobs"][0], role="AI"), "review")
        self.assertEqual(self.run_board(error(403))["jobs"], [])

    def test_cli(self):
        self.open.side_effect = [ok()]
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["greenhouse", "demo", "--no-cache", "--role", "AI"]), 0)
        self.assertEqual(json.loads(output.getvalue())["jobs"][0]["filter"], "match")

    def test_fractional_cli(self):
        row = dict(GH, content="1–3 years of experience")
        self.open.side_effect = [Response(json.dumps({"jobs": [row]}).encode())]
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["greenhouse", "demo", "--no-cache", "--years", "1.3"]), 0)
        self.assertEqual(json.loads(output.getvalue())["jobs"][0]["filter"], "match")

    def test_invalid_years(self):
        for value in ("-1", "NaN", "Infinity", "bad"):
            with self.assertRaises(ValueError):
                assess(jobs(GH)[0], years=value)
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main(["greenhouse", "demo", "--years", value])
        self.open.assert_not_called()

    def test_bad_status_preserves_snapshot(self):
        self.run_board(ok())
        path = Path(self.cache, "greenhouse", "demo.json")
        previous = path.read_bytes()
        result = self.run_board(Response(json.dumps({"jobs": [dict(GH, status=[])]}).encode()))
        self.assertEqual(result["state"], "stale")
        self.assertEqual(path.read_bytes(), previous)

    def test_corrupt_cache_and_unsolicited_304(self):
        self.run_board(ok())
        path = Path(self.cache, "greenhouse", "demo.json")
        path.write_text("[]")
        self.assertEqual(self.run_board(error(304))["state"], "unavailable")
        self.assertEqual(self.run_board(ok())["state"], "fresh")


class AliasTests(unittest.TestCase):
    def test_missing_requisition(self):
        mirror = normalize("lever", "demo", [LEVER], "now")
        self.assertEqual(len(deduplicate(jobs(GH) + mirror)), 1)
        conflict = jobs(GH, dict(GH, requisition_id="R2"))
        self.assertEqual(len(deduplicate(conflict + mirror)), 3)

    def test_metadata_changes(self):
        for native in (1, None):
            rows = jobs(*(dict(GH, id=native, requisition_id=r) for r in (None, "X", "Y")))
            self.assertEqual(len({j["id"] for j in rows}), 1)
            self.assertEqual({j["requisition_id"] for j in deduplicate(rows)}, {None, "X", "Y"})

    def test_alias_evidence(self):
        rows = jobs(GH, dict(GH, id=2, absolute_url=URL+"b"))
        group, = deduplicate(rows)
        self.assertEqual({a["id"] for a in group["provenance"]}, {j["id"] for j in rows})
        self.assertTrue(all(a["requisition_id"] == "R1" for a in group["provenance"]))


class BoardFixtures(unittest.TestCase):
    def test_greenhouse(self):
        row = dict(GH, company_name="Example", updated_at="2025-01-01T00:00:00Z",
                   content="&lt;p&gt;At least 1.5 years of experience&lt;/p&gt;",
                   departments=[{"name": "Research"}], offices=[{"name": "Remote"}])
        job, = normalize("greenhouse", "demo", {"jobs": [row], "meta": {"total": 1}}, "now")
        self.assertEqual(job["employer"], "Example")
        self.assertEqual(job["source_timestamps"]["updated_at"], row["updated_at"])
        self.assertEqual(assess(job, years=1.3), "exclude")

    def test_lever(self):
        row = dict(LEVER, createdAt=1700000000000, workplaceType="remote",
                   categories={"location": "Remote - India", "team": "Research",
                               "allLocations": ["Remote - India"], "commitment": "Full-time"},
                   descriptionPlain="1–3 years of experience", lists=[], additionalPlain="")
        job, = normalize("lever", "demo", [row], "now")
        self.assertEqual(job["locations"], ["Remote - India"])
        self.assertEqual(assess(job, location="India", years=1.3), "match")
        self.assertEqual(assess(job, location="US"), "exclude")

    def test_ashby(self):
        row = dict(ASHBY, isListed=True, location="Remote", secondaryLocations=[],
                   department="Research", employmentType="FullTime", workplaceType="Remote",
                   publishedAt="2025-01-01T00:00:00Z", descriptionPlain="US-only remote role.")
        payload = {"jobs": [row, dict(row, id="B", isListed=False)], "apiVersion": "1"}
        job, = normalize("ashby", "demo", payload, "now")
        self.assertEqual(job["posting_id"], "A")
        self.assertEqual(assess(job, location="India"), "exclude")
        self.assertEqual(assess(job, location="US"), "match")
        unknown, = normalize("ashby", "demo", {"jobs": [ASHBY]}, "now")
        self.assertEqual(assess(unknown, location="India"), "review")

    def test_bad_fields(self):
        for source, payload in [
                ("greenhouse", {"jobs": [dict(GH, location=[])]}),
                ("lever", [dict(LEVER, categories={"allLocations": "unknown"})]),
                ("ashby", {"jobs": [dict(ASHBY, isListed="false")]})]:
            with self.subTest(source=source), self.assertRaises(ValueError):
                normalize(source, "demo", payload, "now")

    def test_unknown_status(self):
        for status in ("pending", None, "unknown"):
            self.assertEqual(assess(jobs(dict(GH, status=status))[0], role="AI"), "review")

    def test_decimal_requirements(self):
        for phrase, expected in [
                ("Minimum of 1.3 years of experience", "match"),
                ("At least 2 years of experience", "exclude"),
                ("1.5–3 years of experience", "exclude"),
                ("1-3 years of experience", "match"),
                ("1 to 3 years of experience preferred", "review"),
                ("3–1 years of experience", "review"),
                ("1–3 years of experience or equivalent", "review"),
                ("1+ years of experience. At least 2 years of experience.", "review")]:
            with self.subTest(phrase=phrase):
                self.assertEqual(assess(jobs(dict(GH, content=phrase))[0], years=1.3), expected)

    def test_conflicting_location(self):
        job, = jobs(dict(GH, content="Remote India only"))
        self.assertEqual(assess(job, location="India"), "review")
        self.assertEqual(assess(job, location="US"), "review")

    def test_lever_sections(self):
        row = dict(LEVER, descriptionPlain="Build models.",
                   lists=[{"text": "<b>Skills &amp; experience</b>",
                           "content": "<li>Python</li><li>At least <b>1</b> year of experience</li>"}],
                   additionalPlain="Minimum of 4 years of experience")
        job, = normalize("lever", "demo", [row], "now")
        self.assertEqual(job["description"].splitlines(), [
            "Build models.", "Skills & experience", "Python",
            "At least 1 year of experience", "Minimum of 4 years of experience"])
        self.assertEqual(assess(job, years=1.3), "review")

    def test_lever_extra_evidence(self):
        for extra in ({"lists": [{"content": "<li>5+ years of experience</li>"}]},
                      {"additionalPlain": "5+ years of experience"}):
            row = dict(LEVER, descriptionPlain="1–3 years of experience", **extra)
            job, = normalize("lever", "demo", [row], "now")
            self.assertEqual(assess(job, years=1.3), "review")

    def test_incompatible_requisitions(self):
        for other in (dict(GH, absolute_url=URL+"b"), dict(GH, id=2, absolute_url=URL+"?gh_src=x")):
            rows = jobs(GH, dict(other, requisition_id="R2"))
            for result in (rows, deduplicate(rows)):
                self.assertEqual(len(result), 2)
                for job in result:
                    self.assertTrue(job["requisition_conflict"])
                    self.assertEqual(assess(job, role="AI"), "review")

    def test_conflict_across_aliases(self):
        group = deduplicate(jobs(GH, dict(GH, id=2, absolute_url=URL+"b")))
        more = jobs(dict(GH, id=3, absolute_url=URL+"b", requisition_id="R2"),
                    dict(GH, id=4, absolute_url=URL+"b", requisition_id=None))
        result = deduplicate(group + more)
        self.assertTrue(all(j.get("requisition_conflict") for j in result))


class Tracking(unittest.TestCase):
    def test_conflict_unique_and_order_independent(self):
        rows = jobs(GH, dict(GH, requisition_id="R2"))
        groups = deduplicate(rows)
        self.assertEqual(groups, deduplicate(reversed(rows)))
        self.assertEqual(len({j["tracking_id"] for j in groups}), 2)
        self.assertEqual(len({j["id"] for j in groups}), 1)
        self.assertTrue(all(d["action"] == "review" for d in reconcile([], groups)))

    def test_confirmed_across_boards(self):
        lever = normalize("lever", "demo", [dict(LEVER, requisitionId="R1",
                          hostedUrl=URL+"b", descriptionPlain=GH["content"],
                          categories={"location": "Remote - US"})], "now")
        first = deduplicate(lever)
        combined = deduplicate(lever + jobs(GH))
        last = deduplicate(jobs(GH))
        self.assertNotEqual(first[0]["id"], combined[0]["id"])
        self.assertEqual(first[0]["tracking_id"], last[0]["tracking_id"])
        self.assertEqual({a["url"] for a in combined[0]["provenance"]}, {URL, URL+"b"})
        self.assertEqual(reconcile(first, combined)[0]["action"], "continue")
        self.assertEqual(reconcile(combined, last)[0]["action"], "continue")

    def test_fallback_to_native_and_late_requisition(self):
        fallback = deduplicate(jobs(dict(GH, id=None, requisition_id=None)))
        native = deduplicate(jobs(dict(GH, requisition_id=None)))
        confirmed = deduplicate(jobs(GH))
        self.assertNotEqual(fallback[0]["id"], native[0]["id"])
        self.assertEqual(reconcile(fallback, native)[0]["action"], "continue")
        decision, = reconcile(native, confirmed)
        self.assertEqual(decision["action"], "review")
        self.assertEqual(decision["candidates"], [native[0]["tracking_id"]])
        self.assertNotEqual(decision["tracking_id"], native[0]["tracking_id"])

    def test_ambiguous_reconciliation_both_directions(self):
        old = deduplicate(jobs(dict(GH, requisition_id=None)))
        split = deduplicate(jobs(GH, dict(GH, id=2, requisition_id="R2")))
        self.assertEqual(len(split), 2)
        self.assertEqual(reconcile(split, old)[0]["action"], "review")
        self.assertEqual([d["action"] for d in reconcile(old, split)], ["review", "review"])

    def test_shared_landing_page_and_distinct_openings(self):
        row = dict(GH, requisition_id=None)
        groups = deduplicate(jobs(row, dict(row, id=2), dict(row, id=3, title="Researcher")))
        self.assertEqual(len({j["tracking_id"] for j in groups}), 3)
        self.assertTrue(all(assess(j, role="AI") == "review" for j in groups))
        distinct = deduplicate(jobs(row, dict(row, id=2, absolute_url=URL+"b")))
        self.assertEqual(len(distinct), 2)
        self.assertEqual(reconcile(distinct[:1], distinct[1:])[0]["action"], "unseen")

    def test_status_is_not_identity(self):
        group, = deduplicate(jobs(GH, dict(GH, status="closed")))
        self.assertEqual(group["observed_status"], "unknown")
        self.assertEqual(assess(group, role="AI"), "review")

    def test_same_source_different_urls(self):
        row = dict(GH, requisition_id=None)
        groups = deduplicate(jobs(row, dict(row, absolute_url=URL+"b")))
        self.assertEqual(len(groups), 2)
        self.assertTrue(all(j["alias_conflict"] for j in groups))
