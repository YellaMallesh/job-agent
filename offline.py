"""Offline planning, supplied observations and duplicate prevention. No transport."""
import hashlib
import json
import re
import sys
from datetime import datetime

from discovery import (COUNTRIES, canonical, decimal_years, endpoint, experience_fit,
                       objects, string)

HOSTS = {"greenhouse": ("boards.greenhouse.io", "job-boards.greenhouse.io"),
         "lever": ("jobs.lever.co",)}
PATHS = {
    "linkedin": r"(?:www\.|in\.)?linkedin\.com/jobs/view/(?:[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*-)?([0-9]+)",
    "naukri": r"(?:www\.)?naukri\.com/job-listings-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*-([0-9]+)",
}
PARAM = r"(?:trk|refId|trackingId|src|utm_[a-z]+)=(?:[\w.+~-]|%[0-9A-Fa-f]{2})+"
QUERY = rf"(?:\?{PARAM}(?:&{PARAM})*)?"


def require(condition):
    if not condition:
        raise ValueError("invalid offline evidence")


def labels(values):
    require(isinstance(values, list))
    return {string(value, True).casefold() for value in values}


def parse_url(raw):
    require(len(raw) <= 2048)
    for source, path in PATHS.items():
        match = re.fullmatch("https://" + path + "/?" + QUERY, raw, re.ASCII)
        if match:
            break
    else:
        raise ValueError("unsupported job URL")
    posting = match[1]
    require(0 < len(posting) <= 32 and posting.strip("0"))
    url = raw.split("?")[0].rstrip("/")
    if source == "linkedin":
        url = "https://www.linkedin.com/jobs/view/" + posting
    else:
        url = url.replace("https://naukri.", "https://www.naukri.")
    return source, posting, url


def intake(row):
    """One structured candidate paste or alert. Never accept verification fields."""
    fields = {"url", "platform", "title", "description", "employer", "locations", "observed_at",
              "channel", "requisition_id", "requisition_evidence", "posted_at"}
    require(isinstance(row, dict) and row.keys() <= fields)
    for key in row.keys() - {"locations"}:
        value = string(row[key], True)
        require(key == "description" or row[key] == value)
        require(len(value) <= 100000 and (key == "description" or value.isprintable()))
    raw = row.get("url", "")
    source = row.get("platform")
    require(source is None or source in PATHS)
    if raw:
        provider, posting, url = parse_url(raw)
        require(source is None or source == provider)
        source = provider
    else:
        require(row.get("description"))
        posting = url = raw = None
    channel = row.get("channel", "candidate")
    require(channel in ("candidate", "alert"))
    for field in ("observed_at", "posted_at"):
        if field in row:
            require(datetime.fromisoformat(row[field]).tzinfo is not None)
    locations = row.get("locations", [])
    labels(locations)
    require(all(place.isprintable() for place in locations))
    req = row.get("requisition_id")
    evidence = row.get("requisition_evidence")
    require(bool(req) == bool(evidence))
    if req:
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}", req)
                and re.fullmatch(r"(?i:requisition(?: id)?|req id):\s*" + re.escape(req), evidence))
    stable = json.dumps([source, source, posting], separators=(",", ":"))
    if not url:
        material = dict(row, channel=channel, description=row["description"].strip())
        canonical = json.dumps(material, sort_keys=True, separators=(",", ":"))
        stable = "provisional:" + hashlib.sha256(canonical.encode()).hexdigest()
    alias = dict(id=stable, url=url, source_url=raw, channel=channel,
                 observed_at=row.get("observed_at"), retrieved_at=None,
                 requisition_id=req, requisition_evidence=evidence)
    return dict(id=stable, source=source, board=source, posting_id=posting, url=url,
                employer=string(row.get("employer")), title=string(row.get("title")),
                description=row.get("description", ""), locations=locations,
                workplace=None, remote_country_restrictions=None, location_conflict=False,
                requisition_id=req, provenance=[alias], retrieved_at=None,
                source_timestamps={}, reported_posted_at=row.get("posted_at"),
                observed_status="unknown", verified=False)


def geography(job):
    places = labels(job["locations"])
    countries = {COUNTRIES.get(c) for c in labels(job.get("remote_country_restrictions") or [])}
    if job.get("location_conflict") or None in countries or len(countries) > 1:
        return None
    local = {"hyderabad", "hyderabad, india", "hyderabad, telangana, india"}
    india = {"remote - india", "remote (india)", "remote, india", "remote india"}
    restrictions = re.findall(r"\b(US|USA|United States|Canada|India)[ -]only\b",
                              job["description"], re.I)
    explicit = {COUNTRIES[c.casefold()] for c in restrictions}
    if explicit and (len(explicit) > 1 or countries != explicit):
        return None
    if re.search(r"\b(?:remote except|excluding|outside|must reside|must be based|"
                 r"not eligible|not available in)\b", job["description"], re.I):
        return None
    if countries and "IN" not in countries:
        return None if places & (local | india) else False
    if (job.get("workplace") or "").casefold() == "remote" and places & local and not countries:
        return None
    if places and places <= local | india:
        return True
    if countries == {"IN"} and places <= {"remote"}:
        return True
    return None


def target(role, years):
    years = decimal_years(years)
    require(years <= 3)
    return re.compile(r"(?<!\w)" + re.escape(string(role, True)) + r"(?!\w)", re.I), years


def uncertain(job):
    return (job.get("verified") is False or any(job.get(k) for k in (
        "stale", "alias_conflict", "location_conflict", "requisition_conflict", "conflict")))


def classify(job, role, years, *, skills=None, mandatory=None, verified=False):
    """Caller independently checks currency and supplies complete required skill evidence."""
    pattern, years = target(role, years)
    relevant = bool(pattern.search(job["title"])) if job["title"] else None
    location = geography(job)
    experience = experience_fit(job["description"], years)
    skills_fit = None
    if mandatory is not None and skills is not None:
        skills_fit = labels(mandatory) <= labels(skills)
    checks = dict(role=relevant, location=location, experience=experience, skills=skills_fit)
    status = job["observed_status"]
    action = "review"
    if verified is True and status in ("listed", "closed") and not uncertain(job):
        if status == "closed" or False in (location, experience, skills_fit):
            action = "exclude"
        elif all(checks.values()) and not re.search(
                r"\b(?:must|mandatory|clearance|citizenship|visa|degree|certification)\b",
                job["description"], re.I):
            action = "match"
    return dict(outcome=action, checks=checks, application_authorized=False)


def plan(boards, role, years, limit, remaining_gets):
    """Rank by strongest single supplied snapshot. Budget assumes zero retries."""
    pattern, years = target(role, years)
    require(all(type(n) is int and n >= 0 for n in (limit, remaining_gets)))
    ranked = {}
    for item in objects(boards):
        source, board = item["source"], item["board"]
        require(source in HOSTS and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", board))
        require(item["evidence_url"] in {f"https://{host}/{board}" for host in HOSTS[source]})
        key = source, board.casefold()
        require(key not in ranked)
        score = 0
        fresh = False
        for job in objects(item.get("snapshots", [])):
            require((job["source"], job["board"]) == (source, board))
            require(string(job["employer"], True).casefold() == string(item["employer"], True).casefold())
            if job.get("observed_status") != "listed" or uncertain(job):
                continue
            geo = geography(job)
            exp = experience_fit(job["description"], years)
            if geo is not False and exp is not False and pattern.search(job["title"]):
                confirmed = job.get("verified") is True and job.get("stale") is False
                fresh, score = max((fresh, score), (confirmed, 1 + 2 * (geo is True) + (exp is True)))
        ranked[key] = dict(source=source, board=board, employer=string(item["employer"], True),
                           evidence_url=item["evidence_url"], endpoint=endpoint(source, board),
                           validation="syntax_only", supplied_fresh=fresh, score=score, retries=0)
    return sorted(ranked.values(), key=lambda b: (not b["supplied_fresh"], -b["score"]))[:min(3, limit, remaining_gets)]


def identity(job):
    """Reuse Phase 2 requisition keys. Never group unknown employers by requisition."""
    employer = job["employer"].strip().casefold()
    req = job.get("requisition_id")
    if employer and req:
        return json.dumps(["v1", employer, "req", req], separators=(",", ":"))
    return job.get("tracking_id") or json.dumps(
        ["v3", employer, job["id"], req], separators=(",", ":"))


def tokens(job):
    yield "key", identity(job)
    if job.get("tracking_id"):
        yield "key", job["tracking_id"]
    require(isinstance(job.get("historical_keys", []), list))
    for key in job.get("historical_keys", []):
        yield "key", string(key, True)
    for alias in objects(job["provenance"]):
        yield "source", string(alias["id"], True)
        if alias.get("url") is not None:
            yield "pair", alias["id"], alias["url"]
            yield "url", string(alias["url"], True)
        if alias.get("requisition_id") and job["employer"]:
            yield "key", identity(dict(job, requisition_id=alias["requisition_id"]))


def reconcile(previous, current, applications):
    """Connected evidence propagates holds only. Never collapse a component."""
    previous, current, applications = map(objects, (previous, current, applications))
    rows = previous + current + applications
    start, end = len(previous), len(previous) + len(current)
    index = {}
    links = []
    for i, row in enumerate(rows):
        require(row["provenance"])
        links.append(set(tokens(row)))
        for token in links[-1]:
            index.setdefault(token, set()).add(i)

    decisions = [None] * len(current)
    for i in range(start, end):
        if decisions[i - start]:
            continue
        component, pending, seen = set(), {i}, set()
        while pending:
            j = pending.pop()
            component.add(j)
            for token in links[j] - seen:
                seen.add(token)
                pending.update(index[token] - component)
        old = [rows[j] for j in sorted(component) if j < start]
        incoming = [j for j in component if start <= j < end]
        held = any(j >= end for j in component)
        for j in incoming:
            job = rows[j]
            key = job.get("tracking_id") or json.dumps(
                ["observation", job["id"], identity(job)], separators=(",", ":"))
            action = "review"
            if held:
                action = "blocked"
            elif len(incoming) == 1 and len(old) <= 1 and all(
                    r["observed_status"] == "listed" and r["employer"]
                    and not uncertain(r)
                    for r in old + [job]):
                if not old:
                    action = "unseen"
                elif (old[0]["tracking_id"] == key and links[j] <= set(tokens(old[0]))
                      and old[0]["requisition_id"] == job["requisition_id"]
                      and old[0]["employer"].casefold() == job["employer"].casefold()
                      and old[0]["title"].casefold() == job["title"].casefold()):
                    action = "continue"
            decisions[j - start] = dict(tracking_id=key, action=action,
                                        candidates=[r["tracking_id"] for r in old],
                                        application_authorized=False)
    return decisions


def unique_fields(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def record(row, group):
    """Bounded projection of trusted Phase 2 rows or historical intake."""
    if "observation" in row:
        require(group != "current" and row.keys() <= {
            "observation", "tracking_id", "aliases", "submission"})
        job = intake(row["observation"])
    else:
        allowed = {"source", "board", "employer", "id", "posting_id", "url", "tracking_id",
                   "title", "description", "locations", "remote_country_restrictions",
                   "workplace", "observed_status", "retrieved_at", "requisition_id",
                   "source_timestamps", "provenance", "aliases", "historical_keys",
                   "submission", "mandatory", "stale", "verified", "conflict",
                   "location_conflict", "alias_conflict", "requisition_conflict"}
        require(row.keys() <= allowed and row["source"] in HOSTS)
        job = dict(row)
        source_endpoint = endpoint(job["source"], string(job["board"], True))
        if job.get("workplace") is not None:
            string(job["workplace"], True)
        posting = job.get("posting_id")
        if posting is not None:
            string(posting, True)
        require(json.loads(job["id"]) == [job["source"], job["board"], posting or job["url"]])
        timestamps = job.get("source_timestamps", {})
        require(isinstance(timestamps, dict) and timestamps.keys() <= {
            "updated_at", "first_published", "createdAt", "publishedAt"})
        require(all(type(v) in (str, int) for v in timestamps.values()))
        for field in ("employer", "title", "id", "retrieved_at"):
            string(job[field], True)
        require(datetime.fromisoformat(job["retrieved_at"]).tzinfo is not None)
        require(canonical(job["url"]) == job["url"])
        require(job["observed_status"] in ("listed", "closed", "unknown"))
        require(isinstance(job["description"], str))
        labels(job["locations"])
        for field in ("remote_country_restrictions", "mandatory", "historical_keys"):
            if job.get(field) is not None:
                labels(job[field])
        for field in ("verified", "stale", "conflict", "location_conflict",
                      "alias_conflict", "requisition_conflict"):
            require(type(job.get(field, False)) is bool)
        job["verified"] = job.get("verified") is True and job.get("stale") is False
        if job.get("requisition_id") is not None:
            string(job["requisition_id"], True)
        job.setdefault("requisition_id", None)
        aliases = objects(job["provenance"])
        require(0 < len(aliases) <= 100)
        require(any(a["id"] == job["id"] and a["url"] == job["url"]
                    and a.get("endpoint") == source_endpoint for a in aliases))
        for alias in aliases:
            require(alias.keys() <= {"id", "url", "endpoint", "retrieved_at", "requisition_id"})
            require(canonical(alias["url"]) == alias["url"])
            if alias.get("requisition_id") is not None:
                string(alias["requisition_id"], True)
        job["provenance"] = list(aliases)
    if group == "previous" or "tracking_id" in row:
        job["tracking_id"] = string(row["tracking_id"], True)
    if "submission" in row:
        require(group == "applications" and row["submission"] in ("applied", "uncertain"))
    if "aliases" in row:
        require(group == "previous" and len(row["aliases"]) <= 100)
        for alias in objects(row["aliases"]):
            job["provenance"].extend(intake(alias)["provenance"])
    return job


def evaluate(data):
    groups = ("previous", "current", "applications", "observations")
    require(isinstance(data, dict) and data.keys() <= {*groups, "plan", "criteria"})
    batches = [objects(data.get(group, [])) for group in groups]
    require(sum(map(len, batches)) <= 200)
    previous, jobs, applications = [
        [record(row, group) for row in rows] for group, rows in zip(groups[:3], batches[:3])]
    jobs.extend(intake(row) for row in batches[-1])
    boards = plan(**data["plan"]) if "plan" in data else []
    decisions = reconcile(previous, jobs, applications)
    if "criteria" in data:
        criteria = data["criteria"]
        require(isinstance(criteria, dict) and criteria.keys() <= {"role", "years", "skills"})
        target(criteria["role"], criteria["years"])
        if "skills" in criteria:
            labels(criteria["skills"])
        for job, decision in zip(jobs, decisions):
            decision["classification"] = classify(
                job, **criteria, mandatory=job.get("mandatory"), verified=job.get("verified"))
    return dict(boards=boards, jobs=jobs, decisions=decisions)


def main():
    try:
        raw = sys.stdin.read(1_000_001)
        require(len(raw) <= 1_000_000)
        data = json.loads(raw, object_pairs_hook=unique_fields)
        print(json.dumps(evaluate(data), allow_nan=False))
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError, AttributeError):
        print('{"error":"invalid offline input"}')
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
