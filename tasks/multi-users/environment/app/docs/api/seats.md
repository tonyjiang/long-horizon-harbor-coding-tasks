# Seats and the rate limit

Routes that show what an account's seats come to in a month (decisions 0015
and 0016) and what limits its seats give it today (decision 0017). They
behave like the other routes of their kind: customer routes need a working
key, admin routes the admin token; a success is `{"data": ...}` and an error
`{"error": {"code": ..., "message": ...}}`. In the admin routes an account id
that does not exist, or was merged into another, is a 404
`account_not_found`.

## The seats object

```json
{
  "account_id": 4,
  "month": "2026-03",
  "days_in_month": 31,
  "days_counted": 31,
  "lines": [
    {"role": "engineer", "usd_per_month": "39.00", "seat_days": 31, "line_usd": "39.00"},
    {"role": "billing", "usd_per_month": "12.00", "seat_days": 30, "line_usd": "11.61"}
  ],
  "members": [
    {"member_id": 12, "email": "kofi.mensah@northwind-robotics.example",
     "engineer_days": 31, "billing_days": 0},
    {"member_id": 13, "email": "signe.dahl@northwind-robotics.example",
     "engineer_days": 0, "billing_days": 30}
  ],
  "total_usd": "50.61"
}
```

`days_in_month` is the number of days in the calendar month. `days_counted`
is the number of its days that have begun: all of them for a month that is
over, and for the current month the days up to and including today. Seat-days
are counted over those days only, as decisions 0016 and 0019 count them,
from the members' role history and the request log as they stand now.

`lines` are the seat lines the month's invoice would carry if it were built
now from those days: one per charged role with at least one seat-day,
`engineer` first, each with its monthly price, its total seat-days and its
amount, worked out as 0016 says, with `days_in_month` as the divisor even
when not all days have been counted. For a month that is over they are the
seat lines of its invoice. `members` lists every member with at least one
charged seat-day in those days, by member id, with their seat-days in each
charged role. `total_usd` is the sum of the lines, before any discount or
credit. Amounts are two-decimal strings.

A month before March 2026 has no seats: `days_counted` is 0, `lines` and
`members` are empty and `total_usd` is `"0.00"`.

## GET /v1/seats

For the owner and billing contacts; an engineer or read-only member gets a
403 `forbidden`. Takes `month=YYYY-MM`, the current month if it is left out,
and answers with the seats object of the caller's account. A `month` that is
not a month, or that has not begun, is a 400 `invalid_parameter`.

## GET /v1/admin/accounts/<id>/seats

The same for an operator, for any account, with the same `month` parameter,
answer and errors.

## GET /v1/admin/accounts/<id>/rate-limit

The limits the account's ordering and quoting are held to at this moment:

```json
{
  "account_id": 2,
  "tier": "enterprise",
  "seats": 4,
  "requests_per_minute": 340,
  "burst": 680
}
```

`seats` is the number of charged seats today, one for each member who held
`engineer` or `billing` at 00:00:00Z today. `requests_per_minute` and
`burst` are the tier's, from `GET /v1/admin/rate-limits`, plus 10 and 20 for
each of those seats.
