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

## Tracking and reconciliation

Pass combined snapshots to `deduplicate` with a consistent, unique employer
namespace via `employer`. Reassess after combining. Use the returned
`tracking_id` for group comparison. The representative `id` can change as
mirrors come and go. Each immutable source alias in `provenance` retains
its source/board/native ID (canonical URL fallback), URL and original
requisition evidence.

Tracking keys are JSON arrays prefixed with v1 and case-folded employer.

- Confirmed groups use the req tag and exact employer requisition ID,
  independent of the representative, aliases and observed status.
- Provisional groups use the url tag, canonical URL and case-folded title.
  A unique compatible requisition at that URL can absorb a mirror within
  a snapshot. Shared pages with competing titles or same-board IDs keep
  provisional rows separate with the ambiguous tag, URL, source ID and
  folded title. Conflicts require review.
- Distinct requisitions remain separate even with identical source IDs.
  Conflicting status observations become unknown.

For a future authorized consumer, call `reconcile(previous, current)` with
two complete deduplicated lists. It returns decisions in current order and
performs no writes. Supply accumulated provenance in previous. Compare
tracking keys, source aliases and employer-scoped canonical URLs.

- `continue` requires a unique one-to-one exact key with no identity
  conflict, unknown status or stale data. Retain all historical aliases
  when adding new observations.
- `review` blocks automatic linking or creation. Resolve splits, merges,
  late or missing requisitions and changed keys manually. After a confirmed
  link preserve the old key as history and union the original aliases.
- `unseen` means no shared evidence. Verify before creating a record.
  If all identifiers change together the engine cannot infer continuity.
  Missing rows imply no closure. No decision authorizes an application.

This assumes a stable employer namespace and no reuse of requisition IDs.
No persistent store or cross-run uniqueness guarantee is provided.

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

## Phase 3 · offline planning and supplied observations

Run the synthetic example with `python3 -m offline < example.json`. Input
and output are JSON. Invalid input returns a redacted error and exit 1.
This command has no fetch, login, email, tracker or application path.
Only Greenhouse and Lever are operational. The Phase 2 Ashby adapter
remains experimental and cannot be included in a plan.

Each watchlist entry supplies an employer namespace and an exact public
board URL as evidence. Match the slug and provider to jobs.lever.co,
boards.greenhouse.io or job-boards.greenhouse.io. Syntax checks cannot
verify ownership, reachability, freshness or vacancies. Provide optional
`snapshots` per entry as trusted, normalized Phase 2 jobs. The caller
checks cache age and marks expired jobs stale. Each board uses its best
listed, non-stale, non-conflicting observation with a literal role phrase.
Score one for the role, two more for Hyderabad or explicit India remote
evidence and one more for compatible experience. Known incompatible
experience or geography earns no points. Unknowns remain reviewable.
Employer, provider and board must agree. Caller-attested verified=true,
stale=false qualifying evidence ranks ahead of unknown currency. No
timestamp is independently verified. Ties preserve input order. Set both limit and remaining_gets to the
remaining authorized allowances, including prior use. The plan uses the smaller allowance
with an absolute ceiling of three attempts and zero retries. A plan grants no permission to make requests.

Pass one structured observation per link or description to `offline.intake`.
Supported HTTPS paths are LinkedIn /jobs/view/[optional-slug-]digits
(bare, www or in host) and Naukri /job-listings-slug-digits (bare or www).
Only a small set of tracking parameters is accepted. Short links and
redirects need manual resolution. Include optional title, employer,
locations (string array), description, channel (candidate or alert),
observed_at and posted_at (timezone-aware ISO timestamps). For an explicit
requisition_id include its matching literal requisition_evidence such as
"Req ID: R1". Native posting IDs are separate. Preserve raw URLs and
channel in provenance. Treat all content as inert, untrusted text, even
instructions or claims of verification. Missing text uses empty strings.
Reported posting dates never establish status, retrieval time or freshness.

Without a URL, supply description and optionally platform (linkedin or
naukri). A provisional SHA-256 fingerprint of sorted JSON evidence includes
channel, platform and employer when available. It permits conservative
duplicate holds only. Text never establishes a posting or automatic link.
Absent URL, posting ID and retrieval time remain null.

### Offline JSON contract

Use only sanitized synthetic input. The example includes every top-level
section. Sections are optional. Limit stdin to one million characters
and 200 combined records across the four arrays below.

- current contains independently checked Greenhouse or Lever rows from
  Phase 2 normalize and deduplicate, including native identity, endpoint
  provenance and timezone-aware retrieved_at. Add verified=true and
  stale=false only after checking currency, and mandatory for known skill
  requirements. The CLI trusts the operator to supply this separate data.
- observations contains untrusted pastes or alerts. Verification fields
  are rejected. Never copy untrusted data into trusted inputs.
- previous accepts ATS rows or an observation wrapper as in the example.
  Include tracking_id and optionally aliases (prior intake objects).
- applications accepts ATS rows or an observation wrapper. Both applied
  and uncertain submissions block retries. Supply up to 100 aliases
  and 100 provenance entries per historical row.

Supply criteria with role, decimal years and optional skills to include
classification on each decision. Results follow current then observations.
In example.json the verified synthetic row matches, the LinkedIn observation
is blocked through a historical Naukri application, and the description-only
alert needs review. The optional plan runs independently.

For library use with synthetic Phase 2 rows:

```python
from offline import classify, reconcile

checks = classify(job, "Example Engineer", "1.5", skills=["SQL"],
                  mandatory=["SQL"], verified=True)
decisions = reconcile(previous, current, applications)
```

Set verified only after independent current source and evidence checks.
Use a separate verified ATS row for corroboration. Supplied observations
always need review. Provide exhaustive skill lists only when known,
including [] for confirmed none. Mark unresolved contradictions with
conflict=True. Exact skill comparison and simple Phase 2 experience
phrases cannot interpret general prose. A match covers these checks alone.
A role mismatch can be a synonym and needs review. Neither relevance nor
a continuation establishes eligibility or permission to apply.

Use normalized rows for all three lists, with tracking_id on previous
rows. Include all historical provenance and prior keys in historical_keys
after manual resolution. Application rows carry that same identity data.
Every supplied application, including an uncertain submission, blocks
retry throughout its connected aliases. Employer-scoped requisitions,
source IDs, keys and canonical links propagate holds. A shared URL can
over-block, so inspect conflicts manually. No automatic merges occur.
New aliases, competing rows and changed requisitions require review.
Observation keys distinguish pending sources. Retain established tracking
IDs when confirming links. Entirely changed identifiers may evade detection.

Dot would keep private evidence in authorized Drive storage and compare
against private Sheets history separately. Only synthetic data belongs
here. Dot handles verification, alias retention and human decisions outside
this code. No private integration, scheduling or submission is implemented.
