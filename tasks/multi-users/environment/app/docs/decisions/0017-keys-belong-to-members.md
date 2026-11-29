# 0017: Keys belong to members, and nothing hangs on a key's value

Date: 2026-02-28
Status: accepted. Amends 0009 and 0014.

## Context

Four things the control plane does for customers' programs were built when an
account had one key, and each of them uses the value of that key as if it
were the account: the webhook signature is keyed with it, idempotency keys
are filed under its hash, the rate limit bucket is the key's, and the
authentication cache remembers it for five minutes. With members holding
keys of their own (0007), each of these goes wrong as soon as a second key
exists. A receiver stops verifying the day the owner's key is replaced. A CI
job that retries with another engineer's key orders twice. Every new key
brings a fresh, full bucket, so a team can order as fast as it can issue
keys. And a key revoked because someone left goes on working for up to five
minutes, or for as long as the clock is held still.

The principle: what an account does may not depend on which key happened to
be used or what its value is, and revoking a key ends only what that key
could do.

## Decision

**The webhook signing secret is the account's.** Every account has one
signing secret. `X-Plentiful-Signature` is `sha256=` and the hex HMAC-SHA256
of the exact body bytes, keyed with that secret as UTF-8, made when the
request is sent, as today; only the key of the HMAC changes.

So that receivers already in service go on verifying without anyone touching
them, the upgrade gives each account a secret equal to the value of its API
key as it stands in the accounts table at the moment of the upgrade, whether
or not that key is still working afterwards. An account created after the
upgrade starts with the value of its first key as its secret. The secret
then stays as it is until it is rotated. Issuing, revoking or expiring keys,
removing members and transferring ownership never change it.

Rotating, by the owner (`POST /v1/account/webhook-secret`) or by an operator
(`POST /v1/admin/accounts/<id>/webhook-secret`, `plentiful webhook
rotate-secret`), replaces it with a new random secret, `whsec_` followed by
48 lowercase hexadecimal characters, which is shown in that answer and never
again (`docs/api/webhook-secret.md`). Every request sent from that moment is
signed with the new secret, including further attempts at deliveries queued
before it.

**Webhooks of merged accounts.** A merged account's webhook URL and signing
secret are dropped with the account (0013): the surviving account keeps its
own URL, or none,
and its own secret, and from the upgrade the events of every evaluation that
is now the survivor's are delivered to the survivor's URL, signed with the
survivor's secret. The merged account's delivery records move to the
surviving account like everything else that hung on it, each keeping the URL
it was queued for, and one still pending is sent there signed with the
survivor's secret; files already written under
`var/webhooks/<merged account id>/` stay where they are. On production this
concerns `Meridian Labs (research)`, whose URL stops receiving events at the
upgrade; Meridian were told.

**Idempotency keys are the account's.** An `Idempotency-Key` on
`POST /v1/evaluations` is scoped to the account, across all its members and
all their keys. A request that repeats an `Idempotency-Key` already used on
the account, with the same body, is answered with the evaluation the first
request created, 200 with `Idempotent-Replay: true`, whichever member and key
sent either of them. It is not a new order, and it is answered with that
evaluation even when the caller is an engineer who did not order it; that
answer is the only place such an engineer sees it, and `GET` on it is still a
404 for them (0009). The same `Idempotency-Key` with a different body is 422
`idempotency_key_reused`, whoever sent it. A caller whose role may not order
gets the 403 `forbidden` of `docs/api/team.md` before any of this is looked
at. Where an account holds two stored uses of the same `Idempotency-Key`, as
merging left on production, the one stored first, by time and then by id,
is the one that counts, for replays and for the 422. This replaces the
paragraph on idempotency keys in 0009, and 0014 rule 8 now only says whose
order each stored use was.

**The rate limit is the account's.** Ordering and quoting take a token from
one bucket per account, whichever member or key made the request. The bucket
holds up to the tier's `burst` plus 20 for each charged seat, and refills at
the tier's `requests_per_minute` plus 10 for each charged seat, per minute,
by the app's clock. The charged seats are the account's seat-days on the UTC
day of the request, as 0015 and 0016 count them: each member who held
`engineer` or `billing` at 00:00:00Z that day is one. Owners and read-only
members add nothing, so an account with an owner alone has exactly its
tier's limits. Seats count whether or not the account is suspended.

Limits are worked out afresh on every request from the tier and the seats of
that day. A bucket keeps its tokens when its limits change: it refills at the
new rate from then on, and tokens above a smaller capacity are cut to it at
the next request. A bucket is full the first time it is used. Buckets kept
per key before the upgrade are discarded, so each account's bucket starts
full. Everything else is as today: a refused request is 429 `rate_limited`
with `Retry-After`, the seconds until one token is back, rounded up and at
least 1; an idempotent replay and a refused order take a token like any
other request; a request that fails authentication takes none.
`GET /v1/admin/accounts/<id>/rate-limit` shows an account's limits for today
(`docs/api/seats.md`).

**Revocation is felt on the next request.** Whether a key works (0007) is
decided at every request from what the database says at that moment. A key
that has been revoked, by a customer, an operator or `plentiful key revoke`
in another process, a key past its expiry, and a key whose member has no role
in force are refused with 401 `unauthorized` on the next request that
carries them, whatever any cache in the API process holds. A cache may save
the work of finding which key a token is, but never the check that it still
works. The same holds the other way: a key issued a moment ago works on its
first request.

## Consequences

On a database where every account has one key, as a seeded one does,
signatures, replays, limits and authentication are exactly what they were.

A customer who revokes the original account key, which on production is the
owner's, still receives webhooks their receiver can verify with that old
value. The secret changes only when somebody rotates it, and the customer
then has to update their receiver.

Adding engineers or billing contacts raises the rate limit from the next
day, not the moment they are added; removing them lowers it from the next
day.
