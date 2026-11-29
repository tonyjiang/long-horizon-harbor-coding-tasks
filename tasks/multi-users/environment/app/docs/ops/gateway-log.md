# The gateway's access log

Every request to `/v1` passes through the gateway before it reaches the
control plane. The gateway writes one line per request to
`var/evidence/gateway/access-YYYY-MM.jsonl`, by the month of the request, in
the order the requests arrived. The files in a var directory cover everything
from the first customer request to the moment the copy was taken.

A line is a JSON object:

```json
{"ts": "2026-01-14T10:00:00Z", "id": "req_5b1c0f3a9d2e", "method": "POST",
 "path": "/v1/evaluations", "status": 201, "key_fp": "5481f0b6fc55b2c4",
 "user": "usr_3f9a1c2b7e", "evaluation_id": 201}
```

`ts` is when the request arrived, to the second, in UTC. `method`, `path`
and `status` are the request and the status the control plane answered with.

`key_fp` is the fingerprint of the bearer key the request carried: the first
16 hexadecimal characters of the SHA-256 of the key. The gateway never logs
a key itself. Requests to `/v1/admin` carry the operators' token, not a key,
and have a null `key_fp`.

`user` is the directory `user_id` of whoever was signed in to the SDK or
command-line client that made the request, or null when nobody was: plain
HTTP calls from scripts carry a key and nothing else. The gateway verifies
the sign-in but does not care whether that identity has anything to do with
the key; the control plane, until now, did not look.

`evaluation_id` is present on a `POST` that created or cancelled an
evaluation, that is, one answered 201 or 200, and gives the evaluation it
created or cancelled. The gateway reads it from the answer.

The control plane's own request log (`api_request_log`) holds the same
requests, one row each, without the fingerprint or the user.

Not every line is a success. Requests refused for a bad body (400), an
unknown key (401) or an evaluation that had already ended (409) are logged
like the rest and did nothing.

Operators also work from the `plentiful` command on the control plane's
host, which does not pass through the gateway and leaves no line here.
