"""ID-based training jobs. Keep v2 name-based addresses separate."""

from ..registry import DomainTool, Op, Param

_JOBS = "/public/v3/jobs"
_JOB = _JOBS + "/{job_id}"
_ID = {"job_id": "job_id"}
_FILTERS = ("status", "search", "author", "allocation", "queue", "cluster", "offset", "limit")

DOMAIN = DomainTool(
    domain="jobs_v3",
    name="mlspace_jobs_v3",
    title="MLSpace Jobs v3",
    summary="Training jobs by ID, visible after acceptance. Use mlspace_jobs for logs and v2 names.",
    actions={
        "list": Op(
            "GET",
            _JOBS,
            query_params={key: key for key in _FILTERS},
            max_limit=1000,
            kind="list",
            help="One workspace page, including newly accepted jobs. For personal jobs, ask for an unknown author before reading.",
        ),
        "get": Op(
            "GET", _JOB, path_params=_ID, required=("job_id",), help="Read state and placement."
        ),
        "get_params": Op(
            "GET",
            _JOB + "/params",
            path_params=_ID,
            required=("job_id",),
            help="Original launch parameters. Environment values are withheld.",
        ),
        "status_history": Op(
            "GET",
            _JOB + "/status-history",
            path_params=_ID,
            required=("job_id",),
            help="Phase and reason changes, oldest first.",
        ),
        "create": Op(
            "POST",
            _JOBS,
            body_field="body",
            required=("body",),
            write=True,
            help="Submit after verifying placement, image and script. Save the returned ID.",
        ),
        "restart": Op(
            "POST",
            _JOB + "/restart",
            path_params=_ID,
            required=("job_id",),
            write=True,
            help="Submit a new job with original parameters. Keep the NEW ID.",
        ),
    },
    params=[
        Param("job_id", str, "Job ID from v3, not a job name."),
        Param("search", str, "Search jobs."),
        Param("author", list[str], "Authors, repeated. Do not infer personal identity."),
        Param("status", list[str], "Status filters, repeated."),
        Param("cluster", str, "Cluster key."),
        Param("queue", str, "Queue."),
        Param("allocation", str, "Allocation."),
        Param("offset", int, "Zero-based offset."),
        Param("limit", int, "Page size."),
        Param(
            "body",
            dict,
            "create: image, cluster, script, workers.instance_type, "
            "optional scheduler with allocation and queue. Do not supply credentials.",
        ),
    ],
    redact_result_keys=("environment",),
)
