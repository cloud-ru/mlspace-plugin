---
name: mlspace-snapshot-jobs
description: "Export a job snapshot or check its status on MLSpace with mlspace_snapshots."
license: MIT
compatibility: Requires the mlspace MCP server and a connected Cloud.ru MLSpace workspace.
---

# Snapshot jobs

## Procedure

1. Select a target workspace. For an existing ID, go straight to status.
2. Create only on request. Call mlspace_snapshots with action=create and body containing cluster_key and requested scope filters such as start_date and end_date. Save the returned ID. Do not resubmit if the result is uncertain.
3. Use action=status with snapshot_id on the same target. Bound retries and report the last observed state. The result URL grants access to the export. Leave it masked unless the user explicitly requests disclosure in a private channel. Never log it.
