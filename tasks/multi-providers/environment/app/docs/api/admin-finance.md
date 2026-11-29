# Admin API: commitments, budgets, bills, journal and site health

The finance routes under `/v1/admin` were built for one provider. This page
says what they take and return now that there are three, and describes the
few routes that are new. It goes with decisions 0012 to 0016, which say what
the figures mean; where this page and a decision seem to differ on meaning,
the decision is right.

Everything here needs the admin bearer token and uses the usual envelopes.
A route not mentioned here is unchanged. Fields are only ever added to what a
route returns today (0008), and a request that does not name a provider gets
what it got before.

In a path, an unknown provider slug is a 404. In a query string or a body,
`provider` must be one of the three slugs, and anything else is a 400.

## Commitments

A commitment gains `provider`, the slug of the provider it is with:

```json
{
  "id": 3,
  "provider": "baseten",
  "instance_type": "A10Gx1",
  "hours_per_month": 150,
  "usd_per_hour": "0.6000",
  "start_month": "2026-01",
  "end_month": "2026-12",
  "note": "",
  "created_at": "2026-03-01T00:00:00Z"
}
```

`GET /v1/admin/commitments` lists every provider's and also takes
`provider=<slug>` beside the filters it has.

`POST /v1/admin/commitments` takes an optional `provider` in the body, `aws`
when left out. `instance_type` must be a SKU of that provider, and the other
fields are checked as they are today; a commitment that overlaps another for
the same provider and SKU is refused as an overlap is today, and one for a
different provider is not an overlap. `"provider": "fireworks"` is a 400:
Fireworks sells no reserved hours. A success is a 201 with the commitment.

`POST /v1/admin/commitments/<id>/end` works on any provider's commitment.

`GET /v1/admin/commitments/utilisation` has a row per commitment and month
for every provider, each row with `provider` added.

## Minimum spend

`GET /v1/admin/providers/<slug>/minimum-spend` lists the minimum-spend
figures on file for a provider, oldest month first:

```json
[{"provider": "fireworks", "month": "2026-01", "minimum_usd": "200.00",
  "note": "", "updated_at": "2026-03-01T00:00:00Z"}]
```

`PUT /v1/admin/providers/<slug>/minimum-spend/<month>` with body
`{"minimum_usd": "200.00", "note": "..."}` (`note` optional) sets the minimum
that applies from that month until a later entry, replacing any entry for the
same month, and answers with the entry. `"0.00"` is allowed and means no
minimum from that month. The amount is read as other dollar amounts are; a
malformed one is a 400, and so is a month that is not a month.

Only Fireworks has a minimum spend. For `aws` and `baseten` the list is
empty and the `PUT` is a 400.

## Cost and margin

`GET /v1/admin/costs/by-provider` rows have the fields `by-instance-type`
rows have today, so beside those listed in `admin-providers.md` each row also
has `aws_reserved_seconds` and `unused_commitment_usd`, the provider's own. A
provider with no job costs in a month but an unused commitment in it has a
row, with zero counts and zero costs.

`costs/by-month`, `costs/by-instance-type` and `margin/by-month` keep their
fields; what `unused_commitment_usd` holds in each is in 0012.

## Budgets

The existing routes are the total budget's. `GET /v1/admin/budgets` lists the
total's entries and `PUT /v1/admin/budgets/<month>` sets one; each entry
gains `"provider": null`.

`GET /v1/admin/providers/<slug>/budgets` and
`PUT /v1/admin/providers/<slug>/budgets/<month>` do the same for one
provider's budget, with the same body and checks, and the entries carry the
slug in `provider`.

`GET /v1/admin/budget/status` answers for the total, as today. With
`provider=<slug>` it answers for that provider. Either way the status has
today's fields plus `provider` (null for the total).

`POST /v1/admin/budget/check` raises whatever is due for the total and for
every provider with a budget, and answers with all the alerts it raised. An
alert has today's fields plus `provider` (null for the total).

`GET /v1/admin/budget/alerts` lists all alerts, the total's and the
providers', oldest first; `provider=<slug>` keeps only that provider's.

## Bills and reconciliation

A bill record gains `provider`, `credit_lines` and `credits_usd`. A run
gains `provider`. Items keep their fields.

`GET /v1/admin/reconcile/bills` lists every provider's bills, in month order
and by provider slug within a month; `provider=<slug>` keeps one provider's.

`POST /v1/admin/reconcile/bills` takes an optional `provider` in the body,
`aws` when left out, and reads `csv` in that provider's format. A month can
hold one bill per provider; a second for the same provider and month needs
`replace`, as today, and replaces only that provider's. A file that is
refused is a 400 with code `aws_bill_rejected`, whichever provider it is
from. A success is a 201 with the bill, and `kept_as` beside `data` as today.

`GET /v1/admin/reconcile/runs` lists every provider's runs, oldest first, and
takes `provider=<slug>` beside `month`.

`POST /v1/admin/reconcile/runs` takes an optional `provider` in the body,
`aws` when left out, and reconciles that provider's bill for the month: a 201
with the run. With no bill imported for that provider and month it is the
404 it is today.

`GET /v1/admin/reconcile/<month>` shows the latest run for AWS, or with
`provider=<slug>` the latest for that provider, with its items as today.

`GET /v1/admin/reconcile/<month>/expected` is the expected AWS bill and takes
no provider.

## Journal

`GET /v1/admin/exports/journal` is unchanged in shape. Which schema version a
month's document carries, and what a version 2 document looks like, is in
0015.

## Site health

`GET /v1/admin/zones/health` is unchanged and lists EC2 zones.

`GET /v1/admin/sites/health` lists every placement site of every provider,
sorted by provider slug and then by site:

```json
[
  {"provider": "aws", "site": "us-east-1a", "window_days": 7, "launched": 61,
   "lost": 1, "loss_percent": "1.64", "avoided": false},
  {"provider": "baseten", "site": "baseten", "window_days": 7, "launched": 0,
   "lost": 0, "loss_percent": null, "avoided": false},
  {"provider": "fireworks", "site": "eu-frankfurt-1", "window_days": 7,
   "launched": 24, "lost": 2, "loss_percent": "8.33", "avoided": true}
]
```

`site` is the zone for AWS, the region for Fireworks and `baseten` for
Baseten. The other fields are those of a zone-health row and mean the same.
`window_days` in the query string works as it does on the zones route.

## Commands

The `plentiful` command follows the routes. Existing commands keep their
arguments and columns and mean what they meant when no provider is named.

- `commitment list`, `commitment purchase`, `budget set`, `budget list`,
  `budget status`, `budget history`, `budget alerts`, `reconcile import`,
  `reconcile bills`, `reconcile run` and `reconcile show` each take
  `--provider SLUG`. Without it the commitment and reconcile commands mean
  AWS, except that the two listings (`commitment list`, `reconcile bills`)
  show every provider's; the budget commands mean the total, and `budget
  alerts` shows all.
- Rows of commitments, utilisation, bills, runs, budgets, budget statuses and
  budget alerts gain a `provider` column; it is empty for the total budget.
- `plentiful commitment minimum set PROVIDER MONTH USD [--note TEXT]` and
  `plentiful commitment minimum list PROVIDER` are the minimum-spend routes.
- `plentiful site health [--window-days N]` is the sites route, with the
  columns `provider`, `site`, `window_days`, `launched`, `lost`,
  `loss_percent`, `avoided`.

All of them take `--format json` like the commands they sit beside.
