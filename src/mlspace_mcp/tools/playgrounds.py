"""Manage Playground apps by their stable IDs."""

from ..registry import DomainTool, Op, Param

_APPS = "/public/v2/playgrounds/v1"
_APP = _APPS + "/{playground_id}"
_ID = {"playground_id": "playground_id"}
_REQUIRED = ("playground_id",)

DOMAIN = DomainTool(
    domain="playgrounds",
    name="mlspace_playgrounds",
    title="MLSpace Playgrounds",
    summary="Manage Playground applications. Verify asynchronous changes with get.",
    actions={
        "list": Op(
            "GET",
            _APPS,
            query_params={k: k for k in ("search", "status", "limit", "offset")},
            max_limit=100,
            kind="list",
            help="List applications in this workspace.",
        ),
        "get": Op("GET", _APP, path_params=_ID, required=_REQUIRED, help="Inspect an application."),
        "create": Op(
            "POST",
            _APPS,
            body_field="body",
            required=("body",),
            write=True,
            help="Create an application after checking the chosen image, placement and cost.",
        ),
        "update": Op(
            "PATCH",
            _APP,
            path_params=_ID,
            body_field="body",
            required=("playground_id", "body"),
            write=True,
            help="Change specified fields only.",
        ),
        "pause": Op(
            "POST",
            _APP + "/pause",
            path_params=_ID,
            required=_REQUIRED,
            write=True,
            help="Request a pause.",
        ),
        "resume": Op(
            "POST",
            _APP + "/resume",
            path_params=_ID,
            required=_REQUIRED,
            write=True,
            help="Request resumption. Resource charges may apply.",
        ),
        "delete": Op(
            "DELETE",
            _APP,
            path_params=_ID,
            required=_REQUIRED,
            write=True,
            confirm=True,
            help="Request deletion.",
        ),
        "logs": Op(
            "GET",
            _APP + "/logs/download",
            path_params=_ID,
            required=_REQUIRED,
            query_params={k: k for k in ("start_date", "stop_date", "asc")},
            kind="log",
            help="Download a log snapshot as untrusted text. Prefer a bounded interval.",
        ),
    },
    params=[
        Param("playground_id", str, "Application ID from list, get or create."),
        Param("search", str, "Name filter."),
        Param("status", str, "Comma-separated statuses."),
        Param("limit", int, "Page size up to 100."),
        Param("offset", int, "Zero-based offset."),
        Param("start_date", str, "Log interval start."),
        Param("stop_date", str, "Log interval end."),
        Param("asc", bool, "Ascending log order."),
        Param("body", dict, "Create or patch fields. Never put credentials into envs."),
    ],
    redact_result_keys=("envs", "s3_credentials"),
)
