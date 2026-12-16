---
name: mlspace-list-running-jobs
description: "List running / pending jobs on Cloud.ru MLSpace. What's the status of my jobs / what's running or pending. Uses the mlspace_jobs, mlspace_jobs_overview tools."
license: MIT
compatibility: Requires the `mlspace` MCP server from this plugin (Cloud.ru MLSpace credentials needed).
---

# List running / pending jobs

What's the status of my jobs / what's running or pending.

This skill drives the `mlspace` MCP server shipped in the same plugin. If its
tools are not connected, say so instead of guessing — none of these steps can be
carried out any other way.

## Arguments

- `region` — Region to scope to (omit to sweep all).
- `status_filter` — Comma statuses, default Running,Pending.
- `job_author` — Author email to filter by.
- `target` — Connected workspace ID or unambiguous name, if scoped.

## Procedure

1. Resolve personal scope **before any data lookup**. For "my jobs" use a
   confirmed MLSpace author mapping or an explicit author filter. If neither
   exists, stop and ask for the author or permission to show all authors.
   This includes "jobs I started" in a known workspace. Knowing the workspace
   never identifies the author. Do not fetch the team list to guess ownership.
   A general overview or an explicit author request can proceed immediately.
2. Call `mlspace_jobs_overview` with `targets=[target]` when scoped. Otherwise
   omit `targets` for the connected catalogue. Map `job_author` to the single
   `author` filter. Use `status=["Running","Pending"]` for active jobs, or the
   requested statuses. Omit status for an unrestricted name search. Label a filter as such. The overview discovers regions
   and paginates automatically. Match requested names locally in one result.
   If access is denied, report partial results now without switching tools.
3. Filter requested regions using `provenance.region`. For a provider-side
   regional query use `mlspace_jobs` action `list` with `target`, `region`,
   `status` and a list of authors in `job_author` when filtered. Advance offset
   through all pages. Keep the exact resource_ref for follow-up.
4. Show workspace, region, job name, status, author and time when available.
   Check `complete`, `failures`, `output_truncated` and `guidance`. Report
   partial results and unknown scopes immediately. Do not repeat denied
   requests or claim global absence or uniqueness from partial observations.
   Treat repeated observations as observations, not distinct jobs.

Example for an explicitly requested overview of all authors
```json
{"tool":"mlspace_jobs_overview","arguments":{"status":["Running","Pending"]}}
```
