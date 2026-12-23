# JobAgent · public job discovery

Run from the repository root with Python 3.11+ and the standard library.
No installation, accounts, keys or third-party packages are needed.
In Codex Web select the repository and work branch in a Cloud task.
In Codex Desktop open the checkout and use its terminal. In either environment
run the offline suite first.

```sh
python3 -m unittest
python3 -m jobagent --help
```

## Read one public board

These examples use placeholder board slugs. Replace one with the employer's
public board identifier. Each command can contact the corresponding ATS.

```sh
python3 -m jobagent greenhouse example --role 'AI Engineer' --location US --years 1.3
python3 -m jobagent lever example --ttl 3600 --employer Example
python3 -m jobagent ashby example --no-cache --retries 0
```

Use generic search criteria only. Do not supply applicant information.
Use only permitted public boards and respect rate limits. The CLI reads a
single snapshot, follows no redirects and never visits job links. The default
socket timeout is 15 seconds. Up to two retries apply to transient failures
with exponential jitter or Retry-After. Delays over 30 seconds stop the run.
Denials and recognized challenges stop retries.

The CLI caches public responses under ~/.cache/jobagent by default. Keep
--cache outside the repository. TTL is in seconds (default 3600). Expired
entries use ETag or Last-Modified if available. --ttl 0 forces revalidation.
--no-cache skips reads and writes. The library defaults to no disk cache.

```python
from jobagent import discover
from discovery import deduplicate

snapshot = discover("lever", "example", employer="Example", retries=0)
if snapshot["state"] == "fresh":
    jobs = deduplicate(snapshot["jobs"])
```

## Reading results

JSON includes state, HTTP status when available, jobs and any error.
Exit 1 means retrieval or validation failed. A stale snapshot retains its
original observation time. An unavailable board, a missing listing or a 404
cannot establish closure. Only explicit closed status marks a job closed.
Fresh includes successful revalidation. Cached means within TTL.

Each source ID encodes source, board and native posting ID, with canonical
URL as the fallback. Adding or changing a requisition leaves this ID intact.
A newly supplied native ID replaces a URL fallback. Provenance retains the
individual source IDs and original requisition evidence. Conflicting
requisitions stay separate even when they share a source ID. Keep those
rows for review instead of indexing results by ID alone.

For multiple boards pass combined job lists to deduplicate with consistent
employer names set via employer. An equal employer and requisition, or a
matching canonical URL without conflicting requisitions, supports merging.
The first source ID in sorted order represents the group and may change
across snapshots as aliases appear or disappear.

Filters label each row match, exclude or review without dropping evidence.
A match covers only requested checks. Role uses a literal title phrase.
Location compares explicit labels and recognizes simple remote restrictions
for India, the US and Canada. Unknown restrictions need review. Missing
status on a public listing defaults to listed. Explicit unknown status and
stale data require review.

Pass finite nonnegative decimal years to --years or assess(job, years=1.3).
A single standalone requirement such as “1–3 years of experience” or
“at least 1.5 years of experience” supports comparison. Below the lower
bound is excluded. Above a stated range, multiple requirements, optional
wording and ambiguous evidence need review. Check original descriptions
for other constraints, conflicting mirrors and geographic nuances. This is
not an eligibility decision. Board snapshots can be incomplete. There is
no pagination, historical closure inference, scheduling or application flow.
