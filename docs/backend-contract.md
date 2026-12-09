# Campus backend dependency

The optional bridge requires a separately installed Campus Assistant backend
that implements these routes. Select it with `--mode bridge` or `--backend-url`.

| HTTP endpoint | Purpose |
| --- | --- |
| `GET /brightspace/status` | Login/sync state and compact freshness projection |
| `GET /items` | Source/course/kind-scoped cached rows, LIKE search or literal browse, limit/offset and response format |
| `GET /items/{item_id}` | Full item plus attachment IDs |
| `GET /items/{item_id}/file-text` | Extracted text with character offset/limit |
| `GET /brightspace/classlist` | Source/course roster, role filter, paging and withheld-field handling |
| `GET /upcoming` | Scoped deadlines with days/overdue_days and limit/offset |
| `GET /changes` | Changes since an ISO UTC timestamp with paging |
| `POST /brightspace/submission-files/{item_id}` | Read own submission-file listings live |
| `POST /brightspace/download/{item_id}` | Get/download a permitted original file |

Requests use the backend's local `Authorization: Bearer` token. Returned records
and status contain timestamps and freshness; the bridge does not cache them.
Structured `MCPFailure` responses preserve error/retryability distinctions;
redaction and untrusted-content labels apply before returning tool output.
HTTP and stdio transports are the same tool implementation. Synthetic contract
tests verify route/parameter forwarding, result schemas, typed errors and auth;
they do not establish institutional permissions or a current live login.
