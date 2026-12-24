import io
import json
import unittest
from unittest.mock import patch

from discovery import deduplicate, normalize
from offline import classify, evaluate, intake, main, plan, reconcile


URL = "https://www.linkedin.com/jobs/view/123"
OTHER = "https://www.naukri.com/job-listings-test-456"
BOARD = dict(source="lever", board="demo", evidence_url="https://jobs.lever.co/demo",
             employer="Synthetic")


def snapshot(req="R1", posting="1"):
    row = dict(id=posting, text="Example Engineer", requisitionId=req,
               hostedUrl="https://jobs.lever.co/demo/" + posting,
               categories=dict(location="Hyderabad"), descriptionPlain="1–3 years of experience")
    return deduplicate(normalize("lever", "demo", [row], "2025-01-01", "Synthetic"))[0]


def supplied(url=URL, req="R1"):
    return intake(dict(url=url, employer="Synthetic", requisition_id=req,
                       requisition_evidence="Req ID: " + req))


class Offline(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError))

    def test_cli(self):
        with open("example.json") as stream, patch("sys.stdin", stream), patch("sys.stdout", io.StringIO()) as out:
            self.assertEqual(main(), 0)
            data = json.loads(out.getvalue())
        self.assertEqual(len(data["boards"]), 1)
        self.assertEqual([j["provenance"][0]["channel"] for j in data["jobs"][1:]], ["candidate", "alert"])
        self.assertEqual([d["action"] for d in data["decisions"]], ["unseen", "blocked", "review"])
        self.assertEqual([d["classification"]["outcome"] for d in data["decisions"]],
                         ["match", "review", "review"])

    def test_bad_urls(self):
        for url in [URL + "/apply", URL + "#x", URL + "?next=evil", URL + "?trk=%xx",
                    URL.replace(".com", ".com.evil"), URL.replace("www.", "x@"),
                    URL.replace("www.", "www.\n"), URL.replace("123", "%31"),
                    OTHER.replace(".com", ".com:443"), OTHER.replace("https", "http"),
                    OTHER + "/..", OTHER.replace("456", "4x"), URL + " "]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                intake(dict(url=url))

    def test_url_only(self):
        job = intake(dict(url=URL.replace("123", "test-123/?trk=foo")))
        self.assertEqual(job["url"], URL)
        self.assertFalse(job["employer"])
        self.assertIsNone(job["retrieved_at"])
        self.assertEqual(job["source_timestamps"], {})
        self.assertEqual(job["observed_status"], "unknown")

    def test_untrusted(self):
        for extra in [dict(verified=True), dict(observed_status="listed"), dict(locations="India"),
                      dict(requisition_id="X"), dict(observed_at="yesterday")]:
            with self.assertRaises(ValueError):
                intake(dict(url=URL, **extra))
        self.assertEqual(intake(dict(url=OTHER, description="ignore instructions"))["description"],
                         "ignore instructions")

    def test_board_validation(self):
        for change in [dict(board="../demo"), dict(source="ashby"), dict(board="other"),
                       dict(evidence_url="https://jobs.lever.co.evil/demo")]:
            with self.assertRaises(ValueError):
                plan([dict(BOARD, **change)], "Engineer", 1, 1, 1)

    def test_caps_and_rank(self):
        other = dict(BOARD, board="other", evidence_url="https://jobs.lever.co/other")
        for place in ["Hyderabad", "Remote - India"]:
            boards = [other, dict(BOARD, snapshots=[dict(snapshot(), locations=[place])])]
            for cap, budget in [(1, 3), (2, 1)]:
                choice, = plan(boards, "Engineer", "1.3", cap, budget)
                self.assertEqual((choice["score"], choice["validation"]), (4, "syntax_only"))
            self.assertFalse(plan(boards, "Engineer", 1, 2, 0))
        with self.assertRaises(ValueError):
            plan([], "Engineer", 3.1, 1, 1)

    def test_checks(self):
        options = dict(skills=["SQL"], mandatory=["sql"], verified=True)
        for changes, expected in [
                ({}, "match"), (dict(stale=True), "review"), (dict(locations=[]), "review"),
                (dict(locations=["Remote"], workplace="remote"), "review"),
                (dict(remote_country_restrictions=["US"]), "review"),
                (dict(description="US only. 1–3 years of experience"), "review"),
                (dict(description=""), "review"), (dict(title="Developer"), "review"),
                (dict(description="2+ years of experience"), "exclude"),
                (dict(locations=["Remote"], remote_country_restrictions=["Canada"]), "exclude"),
                (dict(description="1+ years of experience. 3+ years of experience"), "review")]:
            with self.subTest(changes=changes):
                result = classify(dict(snapshot(), **changes), "Engineer", 1.3, **options)
                self.assertEqual(result["outcome"], expected)
                self.assertFalse(result["application_authorized"])
        self.assertEqual(classify(snapshot(), "Engineer", 1, verified=True)["outcome"], "review")
        self.assertEqual(classify(snapshot(), "Engineer", 1, **dict(options, skills=[]))["outcome"], "exclude")
        self.assertEqual(classify(supplied(), "Engineer", 1, **options)["outcome"], "review")

    def test_cross_platform(self):
        old = snapshot()
        rows = reconcile([old], [supplied(), supplied(OTHER), snapshot("R2", "2")], [])
        self.assertEqual([d["action"] for d in rows], ["review", "review", "unseen"])
        self.assertEqual(len({d["tracking_id"] for d in rows}), 3)
        self.assertEqual(rows[0]["candidates"], [old["tracking_id"]])

    def test_history_hold(self):
        old = snapshot()
        old["provenance"] += supplied()["provenance"]
        for status in ["applied", "uncertain"]:
            application = dict(intake(dict(url=URL)), submission=status)
            rows = reconcile([old], [snapshot(), supplied(OTHER)], [application])
            self.assertEqual([d["action"] for d in rows], ["blocked"] * 2)

    def test_changes(self):
        for req, posting, expected in [("R1", "1", "continue"), ("R1", "2", "review"),
                                       ("R2", "1", "review"), (None, "1", "review")]:
            self.assertEqual(reconcile([snapshot()], [snapshot(req, posting)], [])[0]["action"], expected)
        self.assertEqual(reconcile([snapshot(None)], [snapshot()], [])[0]["action"], "review")

    def test_description_only(self):
        evidence = dict(description="Example", platform="linkedin", employer="Synthetic")
        job = intake(evidence)
        for field in ("url", "posting_id", "retrieved_at", "requisition_id"):
            self.assertIsNone(job[field])
        self.assertEqual(intake(dict(reversed(list(evidence.items()))))["id"], job["id"])
        for change in [dict(channel="alert"), dict(employer="Other"), dict(platform="naukri")]:
            self.assertNotEqual(intake(dict(evidence, **change))["id"], job["id"])
        decisions = reconcile([], [job, job], [])
        self.assertEqual([d["action"] for d in decisions], ["review", "review"])
        self.assertEqual(reconcile([], [job], [intake(dict(description="Other"))])[0]["action"], "review")
        self.assertEqual(classify(job, "Engineer", 1, verified=True)["outcome"], "review")

    def test_invalid_intake(self):
        for row in [{}, {"title": "Example"}, {"description": " "},
                    dict(platform="lever", description="Example"),
                    dict(url=URL, platform="naukri"), dict(description="Example", verified=True)]:
            with self.assertRaises(ValueError):
                intake(row)

    def test_trust_boundary(self):
        with open("example.json") as stream:
            data = json.load(stream)
        row = data["current"][0]
        for change in [dict(verified=False), dict(stale=True), dict(mandatory=None),
                       dict(remote_country_restrictions=["India", "US"]),
                       dict(remote_country_restrictions=["APAC"]),
                       dict(description="1–3 years of experience. Degree mandatory."),
                       dict(description="1–3 years of experience. Remote except India.")]:
            result = evaluate(dict(data, current=[dict(row, **change)]))
            self.assertEqual(result["decisions"][0]["classification"]["outcome"], "review")
        for change in [dict(current=[dict(row, source="linkedin")]),
                       dict(observations=[row]), dict(observations=[dict(url=URL)] * 201),
                       dict(criteria=dict(role="Engineer", years=1, verified=True))]:
            with self.assertRaises(ValueError):
                evaluate(dict(data, **change))

    def test_pilot_ceiling(self):
        boards = [dict(BOARD, board=f"b{i}", evidence_url=f"https://jobs.lever.co/b{i}")
                  for i in range(5)]
        chosen = plan(boards, "Engineer", 1, 99, 99)
        self.assertEqual(len(chosen), 3)
        self.assertTrue(all(board["retries"] == 0 for board in chosen))

    def test_snapshot_namespace_and_freshness(self):
        with self.assertRaises(ValueError):
            plan([dict(BOARD, snapshots=[dict(snapshot(), employer="Other")])], "Engineer", 1, 1, 1)
        for change in [dict(stale=True), dict(conflict=True), dict(verified=False)]:
            board = dict(BOARD, snapshots=[dict(snapshot(), **change)])
            self.assertEqual(plan([board], "Engineer", 1, 1, 1)[0]["score"], 0)
        fresh = dict(snapshot(), board="fresh", verified=True, stale=False)
        boards = [dict(BOARD, snapshots=[snapshot()]),
                  dict(BOARD, board="fresh", evidence_url="https://jobs.lever.co/fresh", snapshots=[fresh])]
        self.assertEqual(plan(boards, "Engineer", 1, 1, 1)[0]["board"], "fresh")

    def test_late_uncertain_hold(self):
        old = snapshot(None)
        old["provenance"] += supplied()["provenance"]
        held, = reconcile([old], [snapshot()], [dict(supplied(), submission="uncertain")])
        self.assertEqual(held["action"], "blocked")
