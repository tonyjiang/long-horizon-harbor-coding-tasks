# Admin API: providers

Four routes for operators, added with the move to three GPU providers. They
sit under `/v1/admin` with the rest of the admin API and behave like it: the
admin bearer token is required (anything else is a 401), a successful answer
is `{"data": ...}`, and an error is `{"error": {"code": ..., "message": ...}}`
with the status codes given below.

The existing routes are not described here. `PUT /v1/admin/quota/<gpu_type>`
and `/v1/admin/aws-prices` still exist and still mean AWS.

## The provider entry

Three of the four routes answer with a provider entry, or a list of them.

```json
{
  "slug": "baseten",
  "name": "Baseten",
  "gpu_types": [
    {
      "gpu_type": "a10g",
      "sku": "A10Gx1",
      "quota": 6,
      "in_use": 2,
      "available": 4,
      "usd_per_hour": "0.6800"
    },
    {
      "gpu_type": "h100",
      "sku": "H100x1",
      "quota": 0,
      "in_use": 0,
      "available": 0,
      "usd_per_hour": null
    }
  ]
}
```

`slug` is the provider's slug and `name` its display name. `gpu_types` has
one item for each GPU type the provider offers, and only those, sorted by
GPU type. In each item `sku` is the provider's SKU for one GPU of that type;
`quota`, `in_use` and `available` are that provider's own figures, with
`available` being `quota` less `in_use`, and a provider that has never been
given quota shows zeros; `usd_per_hour` is the price in effect now as a
four-decimal string, or null if there is none. For AWS, `usd_per_hour` is the
instance-hour price of the instance type from the AWS price sheet.

## GET /v1/admin/providers

Answers with one entry per provider, sorted by slug.

## PUT /v1/admin/providers/<slug>/quota/<gpu_type>

Body: `{"quota": n}`.

Sets that provider's quota for that GPU type and leaves every other
provider's alone. It works for all three providers; for `aws` it does what
`PUT /v1/admin/quota/<gpu_type>` does.

The checks are the ones quota has today, applied to the one provider. `quota`
must be a JSON integer and present (400 otherwise), it cannot be negative
(400), and it cannot be set below what that provider has in use (409);
setting it to exactly what is in use is allowed. An unknown provider is a
404. An unknown GPU type is a 400, and so is a GPU type the provider does not
offer.

Answers with that provider's entry, as `GET /v1/admin/providers` would now
show it.

## PUT /v1/admin/providers/<slug>/prices/<gpu_type>

Body: `{"usd_per_hour": "1.2000", "effective_from": "2026-03-01T00:00:00Z"}`.
`effective_from` is optional and means now when it is left out.

Records a price per GPU-hour for Baseten or Fireworks, from `effective_from`
on. The body is read and checked as the AWS price route reads and checks its
own, and the price behaves from then on as decision 0010 describes.

An unknown provider is a 404. For `aws` this route is a 400: AWS prices are
per instance type and go through the existing `/v1/admin/aws-prices` route.

Answers with that provider's entry.

## GET /v1/admin/costs/by-provider?month=YYYY-MM

Like `GET /v1/admin/costs/by-instance-type`, but with one row per provider
instead of one per instance type, keyed `provider` (the slug). The other
fields of a row are the ones a `by-instance-type` row has, with the same
meaning: `jobs`, `wasted_jobs`, `aws_instance_seconds`, `aws_cost_usd`,
`delivered_aws_cost_usd`, `wasted_aws_cost_usd` and `overhead_aws_cost_usd`.

A row also carries the commitment figures that `by-instance-type` rows have
gained since; those, and the one case in which a provider without costs still
gets a row, are in `admin-finance.md`.

Otherwise only providers that have costs in the month get a row, so a month
in which nothing ran and no commitment went unused answers with an empty
list. `month` is required and checked in
the same way as on `by-instance-type`: without it, or with something that is
not a month, the answer is a 400.
