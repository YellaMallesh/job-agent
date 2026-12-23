# JobAgent development instructions

This is a code-only repository for reusable, read-only recruitment discovery utilities. It must never contain an applicant's résumé, profile, contact details, screening answers, recruiter messages, application records, credentials, cookies, tokens, private document IDs or live operational logs. Use synthetic fixtures. Keep operational state in a separately authorized private store.

## Phase boundaries
- Phase 1: foundation and documentation only. No submissions, schedules, scraping charges or purchases.
- Phase 2 (only when authorized): build small deterministic public ATS GET adapters and tests. No application automation, external accounts or production data.
- The operational agent owns human decisions, fit evaluation, private data and application permissions. Codex handles isolated reusable code. Do not create an independent LLM orchestration framework unless a tested limitation warrants it.

## Discovery contract
Use cached verified data and officially documented public ATS APIs first, then native web/browser research. Respect access controls, terms, robots and reasonable rate limits. Do not use credentialed scraping or unofficial private endpoints. Paid or metered fallbacks are disabled unless explicitly authorized and known to remain within included entitlements.
Normalize employer/board namespace, native posting ID, employer requisition ID (if available), canonical URL, title, locations, country/remote restrictions, description/evidence, source, timestamps and posting state. Keep distinct requisitions distinct; treat cross-site mirrors as aliases only when evidence matches. Use normalized canonical source URL as a fallback ID; uncertain matches require review. An unavailable request is not proof of closure.
Use a bounded retry policy (at most two GET retries with exponential backoff/jitter, respect Retry-After; stop on authentication, CAPTCHA, access denial, or exhausted budget); never blindly retry a submission. Prefer conditional GET, caching and incremental fetch. Validate response schema; use structured redacted errors.

## Development and testing
- Use existing free/included tools only; no external paid services or metered calls. Prefer Python standard library and reviewed dependencies.
- Fixtures must be synthetic and offline by default; any live smoke test must be explicitly in scope, bounded and read-only.
- Test schema validation, normalization, IDs, URL canonicalization, duplicate mirrors vs distinct requisitions, location and experience parsing, stale/closed vs unavailable, retries and rate limits.
- Use a work branch, inspect diffs and test results, and leave merge decisions to the operational agent/user. Never write secrets, profiles or tracker IDs into source, commits, test fixtures, logs, PRs or issue text.
- Report files changed, tests run, failures/limitations and any network or cost implications. Stop at the requested phase boundary.
