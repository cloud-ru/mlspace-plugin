"""Job snapshots. Treat the signed result URL as a credential."""

from ..registry import DomainTool, Op, Param

DOMAIN = DomainTool(
    domain="snapshots",
    name="mlspace_snapshots",
    title="MLSpace Snapshots",
    summary="Create snapshots of job data and check their asynchronous status.",
    actions={
        "create": Op(
            "POST",
            "/public/v2/snapshots",
            body_field="body",
            required=("body",),
            write=True,
            help="Start a snapshot in one cluster. Keep the returned id.",
        ),
        "status": Op(
            "GET",
            "/public/v2/snapshots/{snapshot_id}/status",
            path_params={"snapshot_id": "snapshot_id"},
            required=("snapshot_id",),
            reveal_result_keys=("result",),
            help="Check status. The signed download URL is masked by default.",
        ),
    },
    params=[
        Param("snapshot_id", str, "ID returned by create."),
        Param(
            "body",
            dict,
            "cluster_key and optional allocation_id/name, queue_id/name, "
            "extended_statuses, user_email, start_date and end_date.",
        ),
    ],
    redact_result_keys=("result",),
)
