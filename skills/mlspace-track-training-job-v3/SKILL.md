---
name: mlspace-track-training-job-v3
description: "Track or restart training by ID on MLSpace using mlspace_jobs_v3."
license: MIT
compatibility: Requires the mlspace MCP server and a connected Cloud.ru MLSpace workspace.
---

# Track training job v3

## Procedure

1. Use the requested workspace as target. If ambiguous, ask which connected workspace to use.
2. Call mlspace_jobs_v3 with action=list and optional search or status array. Advance offset by the number returned. Keep the ID of the exact match. A v2 name alone does not identify a v3 submission.
3. Use action=get with job_id for current state and action=status_history for transitions. Use action=get_params for the launch configuration. Environment values are withheld.
4. Restart only on explicit request after checking cost and placement. Use action=restart with job_id once, record the new ID and check it with get. If submission times out, reconcile via list before retrying.
