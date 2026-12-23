"""Normalize public board snapshots without making network requests."""
import html
import json
import re
from html.parser import HTMLParser
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

BOARDS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{}",
}


def endpoint(source, board):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", board):
        raise ValueError("invalid board")
    return BOARDS[source].format(board)


def string(value, required=False):
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise ValueError("invalid text")
    return value.strip()


def identifier(value):
    return str(value) if type(value) is int else string(value) or None


def canonical(value):
    u = urlsplit(string(value, True))
    if u.scheme != "https" or not u.hostname or u.username is not None or u.port:
        raise ValueError("invalid job URL")
    query = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True)
             if not k.lower().startswith("utm_") and k.lower() not in {"gh_src", "ref", "source"}]
    return urlunsplit(("https", u.hostname, u.path.rstrip("/"), urlencode(sorted(query)), u.fragment))


def objects(rows):
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("expected object array")
    return rows


class ListText(HTMLParser):
    """Extract visible Lever list text without loading linked resources."""

    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"li", "p", "div", "br", "ul", "ol"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        self.handle_starttag(tag, ())

    def handle_data(self, data):
        if self.cdata_elem not in {"script", "style"}:
            self.parts.append(data)


def lever_description(row):
    parts = [string(row.get("descriptionPlain"))]
    for section in objects(row.get("lists", [])):
        for field in ("text", "content"):
            parser = ListText()
            parser.feed(string(section.get(field)))
            parser.close()
            parts.extend(line.strip() for line in "".join(parser.parts).splitlines())
    parts.append(string(row.get("additionalPlain")))
    return "\n".join(filter(None, parts))


def flag_conflicts(rows):
    """Check every alias, including those hidden by earlier grouping."""
    def keys(job):
        for alias in job["provenance"]:
            yield alias["id"]
            yield (job["employer"].casefold(), alias["url"])

    evidence = {}
    for job in rows:
        if job["requisition_id"]:
            for key in keys(job):
                evidence.setdefault(key, set()).add(job["requisition_id"])
    for job in rows:
        if any(len(evidence.get(key, ())) > 1 for key in keys(job)):
            job["requisition_conflict"] = True
    return rows


def normalize(source, board, payload, retrieved, employer=None):
    url = endpoint(source, board)
    if source == "lever":
        rows = payload
    elif isinstance(payload, dict):
        rows = payload.get("jobs")
    else:
        raise ValueError("expected board")
    jobs = []
    for row in objects(rows):
        if source == "greenhouse":
            location = row.get("location", {})
            if not isinstance(location, dict):
                raise ValueError("invalid location")
            places = [location.get("name")]
            title, link = row.get("title"), row.get("absolute_url")
            description = re.sub("<[^>]+>", " ", html.unescape(string(row.get("content"))))
            req = row.get("requisition_id")
        elif source == "lever":
            categories = row.get("categories", {})
            if not isinstance(categories, dict) or not isinstance(categories.get("allLocations", []), list):
                raise ValueError("invalid categories")
            places = [categories.get("location"), *categories.get("allLocations", [])]
            title, link = row.get("text"), row.get("hostedUrl")
            description = lever_description(row)
            req = row.get("requisitionId")
        else:
            if type(row.get("isListed", True)) is not bool:
                raise ValueError("invalid visibility")
            if not row.get("isListed", True):
                continue
            places = [row.get("location")]
            places.extend(p.get("location") for p in objects(row.get("secondaryLocations", [])))
            title, link = row.get("title"), row.get("jobUrl")
            description = string(row.get("descriptionPlain"))
            req = row.get("requisitionId")
        locations = list(dict.fromkeys(filter(None, map(string, places))))
        countries = []
        for place in locations:
            match = re.fullmatch(r"remote\s*(?:[-–,:]\s*|\()([a-zA-Z .]+?)\)?(?: only)?", place, re.I)
            if match:
                countries.append(match[1].strip())
        explicit = re.findall(r"\bremote\s*[-:,]?\s*([A-Za-z ]{2,30}) only\b",
                              description, re.I)
        if not explicit and (countries or row.get("isRemote") is True or
                             any(place.lower() == "remote" for place in locations) or
                             string(row.get("workplaceType")).lower() == "remote"):
            explicit = re.findall(r"\b(US|USA|United States|India|Canada)[ -]only\b", description, re.I)
        conflict = bool(explicit and countries and
                        {COUNTRIES.get(c.casefold()) for c in countries} !=
                        {COUNTRIES.get(c.casefold()) for c in explicit})
        if explicit:
            countries = explicit
        if len(locations) > 1 and not explicit and len(countries) != len(locations):
            countries = []
        posting, link = identifier(row.get("id")), canonical(link)
        req = identifier(req)
        name = string(employer or row.get("company_name") or board, True)
        timestamps = {k: row[k] for k in ("updated_at", "first_published", "createdAt", "publishedAt")
                      if row.get(k) is not None}
        for value in timestamps.values():
            identifier(value)
        key = [source, board, posting or link]
        status = string(row.get("status", "listed")).lower()
        if status == "open":
            status = "listed"
        if status not in {"listed", "closed"}:
            status = "unknown"
        stable = json.dumps(key, separators=(",", ":"))
        jobs.append(dict(
            id=stable, source=source, board=board, posting_id=posting,
            requisition_id=req, url=link, title=string(title, True), employer=name,
            locations=locations, remote_country_restrictions=countries or None,
            workplace=string(row.get("workplaceType")) or
                      ("remote" if row.get("isRemote") is True else None),
            description=description, source_timestamps=timestamps,
            observed_status=status, location_conflict=conflict,
            retrieved_at=retrieved,
            provenance=[dict(id=stable, requisition_id=req, endpoint=url, url=link, retrieved_at=retrieved)]))
    return flag_conflicts(jobs)


def deduplicate(jobs):
    """Group on strong evidence. Do not bridge conflicting requisitions."""
    groups = {}
    known = {}
    jobs = list(jobs)
    for job in jobs:
        if job["requisition_id"]:
            known.setdefault((job["employer"].casefold(), job["url"]), set()).add(job["requisition_id"])
    for job in sorted(jobs, key=lambda j: (j["id"], j["requisition_id"] or "")):
        req = job["requisition_id"]
        candidates = known.get((job["employer"].casefold(), job["url"]), set())
        if not req and len(candidates) == 1:
            req = next(iter(candidates))
        key = (job["employer"].casefold(), job["observed_status"],
               ("req", req) if req else ("url", job["url"]))
        if key not in groups:
            groups[key] = dict(job, requisition_id=req, provenance=list(job["provenance"]))
        else:
            group = groups[key]
            if job.get("requisition_conflict"):
                group["requisition_conflict"] = True
            if job.get("alias_conflict") or job.get("location_conflict") or any(
                    group[k] != job[k] for k in ("title", "description", "remote_country_restrictions")):
                group["alias_conflict"] = True
            for field in ("locations", "remote_country_restrictions"):
                merged = list(dict.fromkeys((group[field] or []) + (job[field] or [])))
                group[field] = merged or group[field]
            for alias in job["provenance"]:
                if alias not in group["provenance"]:
                    group["provenance"].append(alias)
    return flag_conflicts(list(groups.values()))


def decimal_years(value):
    try:
        years = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("expected decimal years") from None
    if not years.is_finite() or years < 0:
        raise ValueError("expected finite nonnegative years")
    return years


NUMBER = r"\d+(?:\.\d+)?"
EXPERIENCE = re.compile(
    rf"(?:required:\s*)?(?:(?:minimum of|at least)\s+({NUMBER})\+?"
    rf"|({NUMBER})\s*(?:[-–—]|to)\s*({NUMBER})|({NUMBER})\+)"
    r"\s+years?\s+of\s+experience(?:\s+required)?[.!]?", re.I)


def experience_fit(description, years):
    clauses = re.split(r"[\n;]+|(?<=[.!])\s+", description)
    evidence = [c.strip() for c in clauses if re.search(r"\b(?:years?|yrs?)\b", c, re.I)]
    match = EXPERIENCE.fullmatch(evidence[0]) if len(evidence) == 1 else None
    if not match:
        return None
    minimum, low, high, plus = match.groups()
    if low:
        if Decimal(low) > Decimal(high) or years > Decimal(high):
            return None
        return years >= Decimal(low)
    return years >= Decimal(minimum or plus)


COUNTRIES = {"us": "US", "usa": "US", "united states": "US", "india": "IN",
             "in": "IN", "ca": "CA", "canada": "CA"}


def assess(job, role=None, location=None, years=None):
    checks = {}
    if role:
        pattern = r"(?<!\w)" + re.escape(role) + r"(?!\w)"
        checks["role"] = bool(re.search(pattern, job["title"], re.I))
    if location:
        target = location.casefold()
        restrictions = job["remote_country_restrictions"]
        places = restrictions or job["locations"]
        checks["location"] = True if target in map(str.casefold, places) else None
        if restrictions:
            allowed = {COUNTRIES.get(c.casefold().removesuffix(" only")) for c in restrictions}
            checks["location"] = None
            if target in COUNTRIES and None not in allowed:
                checks["location"] = COUNTRIES[target] in allowed
        if job.get("location_conflict") or target in {"unknown", "n/a", "unspecified"}:
            checks["location"] = None
    if years is not None:
        checks["experience"] = experience_fit(job["description"], decimal_years(years))
    if (job.get("requisition_conflict") or job.get("alias_conflict") or
            job.get("stale") or job["observed_status"] == "unknown"):
        return "review"
    if job["observed_status"] == "closed" or False in checks.values():
        return "exclude"
    return "review" if not checks or None in checks.values() else "match"
