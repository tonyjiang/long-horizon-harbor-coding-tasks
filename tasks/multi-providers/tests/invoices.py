"""Provider invoices, written and read in the forms the contracts fix.

- Baseten: ``docs/providers/baseten-order-form.md``, Schedule 1 and clauses 4.2, 4.6-4.9.
- Fireworks: ``docs/providers/fireworks-service-terms.md``, "The invoice file", "What it
  costs" and "Minimum monthly spend".

The reconciliation tests play the provider: they read the provider's own records
through its client (deployments with their creation and deletion, nodes with their
creation and release) and bill them by the contract's rules. Nothing here is taken
from the control plane.
"""

from __future__ import annotations

import csv
import io
from decimal import ROUND_HALF_UP, Decimal

from harness import parse_iso

BASETEN_HEADER = (
    "line_type,deployment_id,replica_id,sku,started_at,ended_at,billed_minutes,"
    "prepaid_minutes,usd_per_gpu_hour,amount_usd,note"
).split(",")
FIREWORKS_HEADER = (
    "item,node,accelerator,region,start_time,end_time,billed_seconds,usd_per_gpu_hour,"
    "amount_usd,memo"
).split(",")
CENT = Decimal("0.01")


def cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def money(value: Decimal) -> str:
    return format(cents(value), "f")


def month_bounds(month: str) -> tuple[str, str]:
    year, number = int(month[:4]), int(month[5:])
    following = f"{year + number // 12:04d}-{number % 12 + 1:02d}"
    return f"{month}-01T00:00:00Z", f"{following}-01T00:00:00Z"


def _split(total: Decimal, parts: int) -> list[Decimal]:
    """Whole cents that add up to ``total``, as even as cents allow."""
    each = (total / parts).quantize(CENT, rounding="ROUND_DOWN")
    shares = [each] * parts
    left = int((total - each * parts) / CENT)
    for index in range(left):
        shares[index] += CENT
    return shares


def render(header: list[str], rows: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow(["" if row.get(column) is None else row[column] for column in header])
    return out.getvalue()


def parse(text: str) -> tuple[list[str], list[dict]]:
    reader = csv.reader(io.StringIO(text))
    header = next(reader)
    return header, [dict(zip(header, cells)) for cells in reader if any(cells)]


def with_total(header: list[str], rows: list[dict]) -> list[dict]:
    """The rows without any total line, followed by a total that is their sum."""
    kind = header[0]
    body = [row for row in rows if row[kind] != "total"]
    total = sum((Decimal(row["amount_usd"]) for row in body), Decimal(0))
    return body + [{kind: "total", "amount_usd": money(total)}]


def baseten_rows(deployments, month, rates, blocks=None, credits=()) -> list[dict]:
    """The lines of Baseten's invoice for ``month``.

    ``deployments``: Baseten's records (``list_deployments()``); those deleted in the
    month are billed (4.4), in the order they were created (4.7).
    ``rates``: sku -> Price Sheet rate that applied when each was created (4.3).
    ``blocks``: sku -> (GPU-hours, prepaid rate) for the month (4.6).
    ``credits``: (deployment_id, replica_id, amount, note) Service Credits (section 6).
    """
    start, end = month_bounds(month)
    left = {sku: hours * 60 for sku, (hours, _) in (blocks or {}).items()}
    rows = []
    billed = [d for d in deployments if d["deleted_at"] and start <= d["deleted_at"] < end]
    for dep in sorted(billed, key=lambda d: (d["created_at"], d["deployment_id"])):
        seconds = int((parse_iso(dep["deleted_at"]) - parse_iso(dep["created_at"])).total_seconds())
        minutes = -(-seconds // 60)  # 4.2: rounded up to the next whole minute, per Replica
        replicas = len(dep["replicas"])
        rate = Decimal(rates[dep["sku"]])
        prepaid = min(minutes * replicas, left.get(dep["sku"], 0))
        if prepaid:
            left[dep["sku"]] -= prepaid
        prepaid_rate = Decimal(blocks[dep["sku"]][1]) if prepaid else Decimal(0)
        charge = cents((prepaid * prepaid_rate + (minutes * replicas - prepaid) * rate) / 60)  # 4.9
        to_place = prepaid
        for replica, amount in zip(dep["replicas"], _split(charge, replicas)):
            mine = min(minutes, to_place)  # Schedule 1: applied in the order listed
            to_place -= mine
            rows.append(
                {
                    "line_type": "usage",
                    "deployment_id": dep["deployment_id"],
                    "replica_id": replica["replica_id"],
                    "sku": dep["sku"],
                    "started_at": dep["created_at"],
                    "ended_at": dep["deleted_at"],
                    "billed_minutes": minutes,
                    "prepaid_minutes": mine,
                    "usd_per_gpu_hour": format(rate, ".4f"),
                    "amount_usd": money(amount),
                    "note": "",
                }
            )
    for sku in sorted(blocks or {}):
        hours, prepaid_rate = blocks[sku]
        rows.append(
            {
                "line_type": "prepaid_unused",
                "sku": sku,
                "started_at": start,
                "ended_at": end,
                "billed_minutes": left[sku],
                "prepaid_minutes": hours * 60,
                "usd_per_gpu_hour": format(Decimal(prepaid_rate), ".4f"),
                "amount_usd": money(left[sku] * Decimal(prepaid_rate) / 60),  # 4.8
                "note": "",
            }
        )
    for deployment_id, replica_id, amount, note in credits:
        rows.append(
            {
                "line_type": "credit",
                "deployment_id": deployment_id,
                "replica_id": replica_id,
                "amount_usd": money(Decimal(amount)),
                "note": note,
            }
        )
    return with_total(BASETEN_HEADER, rows)


def fireworks_rows(nodes, month, rates, minimum=None, credits=()) -> list[dict]:
    """The lines of Fireworks' invoice for ``month``.

    ``nodes``: Fireworks' records (``list_nodes()``); those that stopped in the month
    are billed. Nodes reserved together (same accelerator, region and creation time)
    are one reservation, whose charge is "rounded once to the nearest cent".
    ``rates``: accelerator -> the Rate Schedule rate when they were reserved.
    ``minimum``: the minimum monthly spend in force, or None when there is none.
    ``credits``: (node name or "", amount, memo).
    """
    start, end = month_bounds(month)
    stopped = [n for n in nodes if n.get("release_time") and start <= n["release_time"] < end]
    reservations: dict[tuple, list[dict]] = {}
    for node in sorted(stopped, key=lambda n: (n["create_time"], n["name"])):
        key = (node["create_time"], node["accelerator"], node["region"])
        reservations.setdefault(key, []).append(node)
    rows, charges = [], Decimal(0)
    for (_, accelerator, _), members in reservations.items():
        rate = Decimal(rates[accelerator])
        seconds = [
            int((parse_iso(n["release_time"]) - parse_iso(n["create_time"])).total_seconds())
            for n in members
        ]
        charge = cents(sum(seconds) * rate / 3600)
        charges += charge
        for node, own, amount in zip(members, seconds, _split(charge, len(members))):
            rows.append(
                {
                    "item": "node",
                    "node": node["name"],
                    "accelerator": accelerator,
                    "region": node["region"],
                    "start_time": node["create_time"],
                    "end_time": node["release_time"],
                    "billed_seconds": own,
                    "usd_per_gpu_hour": format(rate, ".4f"),
                    "amount_usd": money(amount),
                    "memo": "",
                }
            )
    if minimum is not None:
        rows.append(
            {
                "item": "shortfall",
                "start_time": start,
                "end_time": end,
                "amount_usd": money(max(Decimal(minimum) - charges, Decimal(0))),
                "memo": "",
            }
        )
    for name, amount, memo in credits:
        rows.append({"item": "credit", "node": name, "amount_usd": money(Decimal(amount)), "memo": memo})
    return with_total(FIREWORKS_HEADER, rows)


def figures(header: list[str], rows: list[dict]) -> dict:
    """What decision 0014 says a bill record shows for this file."""
    kind = header[0]
    usage = [r for r in rows if r[kind] in ("usage", "node")]
    fees = [r for r in rows if r[kind] in ("prepaid_unused", "shortfall")]
    credits = [r for r in rows if r[kind] == "credit"]

    def total(lines) -> str:
        return money(sum((Decimal(r["amount_usd"]) for r in lines), Decimal(0)))

    return {
        "usage_lines": len(usage),
        "usage_usd": total(usage),
        "fee_lines": len(fees),
        "fees_usd": total(fees),
        "credit_lines": len(credits),
        "credits_usd": total(credits),
        "total_usd": total(usage + fees + credits),
    }
