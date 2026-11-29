# 0019: A seat-day is charged only when the member used a key that day

Date: 2026-02-28
Status: accepted. Amends 0015 and 0016.

## Context

When finance took March's seat figures to customers (0016), two of them
pointed out that most of the engineers on their Schedules come and go: a
contractor sits on the Schedule for a quarter and calls the API in two weeks
of it. They asked to pay for the days on which a person actually worked with
us, not for the days their name was on a list. Sales agreed, on the
condition that it is something both sides can check: our request log names
the member and key of every request made with a member's key (0009), and `GET /v1/requests` shows it
to the owner.

March has already been agreed with customers as 0016 counts it, so the
change starts with April.

## Decision

This record supersedes the corresponding sentences of 0015 and 0016.
Everything else in them stands, the 00:00 UTC rule and the divisor included.

**A seat-day needs a used key.** For every day from 2026-04-01 on, a member
has a seat-day in a role on a day only if 0016 gives them one, that is they
held the role at 00:00:00Z, and also the member used one of their keys on
that day. The role the day is charged in is still the one held at 00:00:00Z,
whatever the member's role was when they made the request. Days from
2026-03-01 to 2026-03-31 are charged as 0016 says, without regard to use, and
days before 2026-03-01 are never charged.

**What counts as use.** A member used a key on a day when the control
plane's request log, the table `api_request_log`, holds at least one row
that names that member, whose status is anything other than 401, and whose
`created_at` falls on that day, from 00:00:00Z up to but not including the
next 00:00:00Z. `created_at` is the app's clock when the request was
answered, and the member a row names is the member whose key the request
carried, as 0009 records it and `GET /v1/requests` shows it (`member_id`).
Nothing else is read for this: not the gateway's access logs in
`var/evidence/gateway/`, not who was signed in to the client, not events or
evaluations.

In practice that means:

- Any customer route under `/v1` counts, reading as much as writing: a
  `GET /v1/account` is as good as an order. A path or method that is not a
  route of the API names nobody and does not count. Every answer counts
  except 401, so a 400, a 403 `forbidden`, a 404, a 409, a 422, a 429 `rate_limited`, an
  idempotent replay and a 403 `account_suspended` all do. A suspended
  account's members still hold their seats (clause 9.3) and a request their
  key makes while it is suspended is use.
- A request refused with 401 is never use, whatever key it carried: an
  unknown key, a malformed header, a revoked or expired key, or the key of a
  member who has no role in force at that moment.
- Requests to `/v1/admin` carry the operators' token and name no member, and
  the `plentiful` command never reaches the request log. Nothing an operator
  does, including issuing a key for a member or acting on their account,
  is use by that member.
- Any of the member's keys will do, including one revoked or expired later,
  as long as the request it made was not refused with 401. A key belongs to the
  member it was issued to, so a key the owner issues for an engineer is the
  engineer's, and issuing it is the owner's request, not the engineer's.
  However many keys and requests, a member has at most one seat-day a day.
- A request is in the log once it has been answered. The request that asks
  for a seats report (`docs/api/seats.md`) is therefore not counted in its
  own answer; the next request sees it.
- A member added during a day who calls the API that day has no seat-day for
  it, since they held no role at 00:00:00Z. A member removed during a day who
  called the API earlier that day keeps the seat-day.
- A day on which the log names nobody has no seat-days, even if the log was
  not recording members on that day because the upgrade had not yet run.

**What the invoice and the seats report show.** A seat line's seat-days
are the seat-days of this record, and nothing else about the line changes:
its description gives their number, its amount is the monthly price times
that number divided by the days in the month, rounded once for the line
(0016), and it is discounted, paid with credit, and carried to margin
(`seat_usd`) and the journal (4010) as 0015 says. A role whose members have
no such seat-day in the month has no line, and an account with no
delivered trials and no seat-day in a month gets no invoice for it. Seat
lines are worked out from the role history and the request log as they
stand when the draft is built, and again when it is rebuilt; rows of the
request log are never deleted.

The seats report (`docs/api/seats.md`) counts the same seat-days over its
`days_counted`: its `lines` and `total_usd` are worked out from them, its
`members` are the members with at least one of them, with their
`engineer_days` and `billing_days`, and `days_in_month` and `days_counted`
are as before. For the current month, today's seat-days are those of the
requests answered so far today.

**The rate limit does not follow.** 0017 counts the charged seats of the day
of a request "as 0015 and 0016 count them". That count stays 0016's alone:
each member who held `engineer` or `billing` at 00:00:00Z that day is one
seat, whether or not they use a key that day. A day's limits are fixed at
its start; they cannot wait for the day's requests.
`GET /v1/admin/accounts/<id>/rate-limit` is unchanged.

## Consequences

An account with an owner alone is unaffected, as before: owners pay nothing.

From April a member who never calls the API costs nothing, and an account
with no trials in a month and no member who used a key in it gets no
invoice for that month. Nothing changes for March.

Adding an engineer still raises the account's rate limit from the next day,
whether or not they use their key.
