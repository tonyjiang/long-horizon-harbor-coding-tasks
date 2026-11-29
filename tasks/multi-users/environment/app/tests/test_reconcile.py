"""AWS's bill against our books: reading it, storing it, and line-by-line reconciliation."""

import hashlib
from decimal import Decimal as D

import pytest

from plentiful import clock, config, events, jobs, notifications, reconcile
from plentiful.costs import commitments, job_costs

from billing_helpers import at, close_march, create_suites, run_job, set_aws_prices

HEADER = "line_type,instance_id,instance_type,zone,start,end,billed_seconds,rate,amount"
GHOST = "i-0123456789abcdef0"


@pytest.fixture
def priced(conn, fleet):
    set_aws_prices(conn)
    create_suites(conn)
    notifications.register()


@pytest.fixture
def march(conn, account, aws, priced):
    """Five a10g jobs of one instance and one of two, an hour each, then April."""
    started = [
        run_job(conn, aws, account, f"2026-03-0{day} 10:00:00", 3600) for day in range(3, 8)
    ]
    started.append(run_job(conn, aws, account, "2026-03-10 10:00:00", 3600, gpu_count=2))
    close_march()
    return started


def usage_line(instance_id=GHOST, amount="2.012000", day="05", seconds=7200, zone="us-east-1a"):
    return (
        f"Usage,{instance_id},g5.xlarge,{zone},2026-03-{day}T10:00:00Z,"
        f"2026-03-{day}T12:00:00Z,{seconds},1.006000,{amount}"
    )


def bill_text(*lines):
    return "\n".join([HEADER, *lines]) + "\n"


def our_bill(conn, change=None):
    """The bill we expect for March, optionally doctored line by line."""
    lines = reconcile.expected_lines(conn, 2026, 3)
    if change:
        lines = [changed for changed in map(change, lines) if changed is not None]
    return reconcile.render_csv(lines)


def reconciled(conn, text):
    reconcile.import_bill(conn, text, replace=True)
    return reconcile.run(conn, 2026, 3)


def counts(run):
    return (run["matched"], run["missing_on_ours"], run["missing_on_theirs"], run["drifted"])


def notices(conn):
    return [e for e in notifications.outbox(conn) if e["event_name"] == "reconcile.discrepancies"]


def a_months_worth(month, lines=1000):
    """A bill the size of a real month, for one instance type."""
    rows = []
    for number in range(lines):
        instance_id = "i-" + hashlib.sha1(f"{month}:{number}".encode()).hexdigest()[:17]
        rows.append(
            f"Usage,{instance_id},g5.xlarge,us-east-1b,{month}-03T10:00:00Z,"
            f"{month}-03T11:00:00Z,3600,1.006000,1.006000"
        )
    return bill_text(*rows)


# -- reading ------------------------------------------------------------------


def test_parse_reads_usage_and_fee_lines():
    month, lines = reconcile.parse_bill(
        bill_text(
            usage_line(),
            "CommitmentFee,,p5.4xlarge,,2026-03-01T00:00:00Z,2026-04-01T00:00:00Z,"
            "86400,4.3,103.2",
        )
    )
    assert month == "2026-03"
    usage, fee = lines
    assert (usage["line_no"], usage["instance_id"], usage["zone"]) == (2, GHOST, "us-east-1a")
    assert (usage["billed_seconds"], usage["amount"]) == (7200, D("2.012000"))
    assert (fee["line_type"], fee["instance_id"], fee["zone"]) == ("CommitmentFee", None, None)
    assert (fee["rate"], str(fee["amount"])) == (D("4.3"), "103.200000")


def test_parse_lists_every_problem_with_its_line():
    text = bill_text(
        usage_line(),
        usage_line("i-xyz"),
        usage_line("i-0123456789abcdef1", zone="eu-west-1a"),
        usage_line("i-0123456789abcdef2", amount="-1"),
        usage_line("i-0123456789abcdef3", seconds=30),
        usage_line(),
        "Refund,,g5.xlarge,,2026-03-01T00:00:00Z,2026-04-01T00:00:00Z,0,0,5.00",
        "CommitmentFee,i-0123456789abcdef4,g5.xlarge,,2026-03-01T00:00:00Z,"
        "2026-04-01T00:00:00Z,0,0.6,0",
        usage_line("i-0123456789abcdef5") + ",extra",
        "Usage,i-0123456789abcdef6,g5.xlarge,us-east-1a,2026-04-02T10:00:00Z,"
        "2026-04-02T12:00:00Z,7200,1.006,2.012",
    )
    with pytest.raises(reconcile.BillRejected) as rejected:
        reconcile.parse_bill(text)
    assert [str(error) for error in rejected.value.errors] == [
        "line 3, instance_id: not an EC2 instance id: 'i-xyz'",
        "line 4, zone: not an availability zone of us-east-1: 'eu-west-1a'",
        "line 5, amount: not an amount: '-1'",
        "line 6, billed_seconds: EC2 bills at least 60 seconds",
        "line 7: repeats line 2",
        "line 8, line_type: unknown line type 'Refund'",
        "line 9, instance_id: must be empty on a CommitmentFee line",
        "line 10: expected 9 cells, got 10",
        "line 11: belongs to 2026-04, not 2026-03",
    ]
    assert "9 problem(s) in the bill" in str(rejected.value)


@pytest.mark.parametrize(
    "text, message",
    [
        ("instance,amount\n", "the header must be line_type,instance_id"),
        (HEADER + "\n", "the bill has no lines"),
        ("", "the header must be"),
    ],
)
def test_parse_refuses_a_file_that_is_not_a_bill(text, message):
    with pytest.raises(reconcile.BillRejected, match=message):
        reconcile.parse_bill(text)


def test_the_month_can_be_given(conn):
    with pytest.raises(reconcile.BillRejected, match="belongs to 2026-03, not 2026-02"):
        reconcile.parse_bill(bill_text(usage_line()), "2026-02")


# -- storing ------------------------------------------------------------------


def test_import_stores_the_bill_and_its_lines(conn):
    text = bill_text(
        usage_line(),
        usage_line("i-0123456789abcdef1", amount="0.333333"),
        "CommitmentFee,,g5.xlarge,,2026-03-01T00:00:00Z,2026-04-01T00:00:00Z,3600,0.6,0.6",
    )
    bill = reconcile.import_bill(conn, text, source="march.csv")
    assert (bill["month"], bill["usage_lines"], bill["fee_lines"]) == ("2026-03", 2, 1)
    assert (bill["usage_usd"], bill["fees_usd"], bill["total_usd"]) == (
        D("2.35"), D("0.60"), D("2.95"),
    )
    assert (bill["source"], bill["imported_at"]) == ("march.csv", "2026-03-02T09:00:00Z")
    assert bill["sha256"] == hashlib.sha256(text.encode()).hexdigest()
    lines = reconcile.bill_lines(conn, "2026-03")
    assert [line["line_no"] for line in lines] == [2, 3, 4]
    stored = conn.execute("SELECT amount_usd FROM aws_bill_lines ORDER BY id").fetchall()
    assert [row[0] for row in stored] == ["2.012000", "0.333333", "0.600000"]
    assert [line["aws_instance_id"] for line in reconcile.bill_lines(conn, "2026-03", "Usage")] == [
        GHOST, "i-0123456789abcdef1",
    ]
    assert events.history(conn, "aws.bill.imported")[-1]["payload"] == {
        "month": "2026-03", "bill_id": bill["id"], "lines": 3, "total_usd": "2.95",
    }
    assert [b["month"] for b in reconcile.bills(conn)] == ["2026-03"]


def test_a_month_is_imported_once_unless_replaced(conn, march):
    first = reconciled(conn, our_bill(conn))
    with pytest.raises(reconcile.ReconcileError, match="already imported"):
        reconcile.import_bill(conn, our_bill(conn))
    replaced = reconcile.import_bill(conn, bill_text(usage_line()), replace=True)
    assert replaced["usage_lines"] == 1
    assert reconcile.runs(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM reconciliation_items").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM aws_bill_lines").fetchone()[0] == 1
    assert first["status"] == "reconciled"


def test_a_rejected_bill_stores_nothing(conn):
    with pytest.raises(reconcile.BillRejected):
        reconcile.import_bill(conn, bill_text(usage_line(), usage_line()))
    assert reconcile.bills(conn) == []
    with pytest.raises(reconcile.BillNotFound, match="no AWS bill imported for 2026-03"):
        reconcile.get_bill(conn, "2026-03")


def test_a_bill_is_stamped_by_the_data_directory_clock(conn):
    clock.unfreeze()
    clock.pin(at("2026-03-03 07:00:00"))
    january = reconcile.import_bill(conn, a_months_worth("2026-01"))
    assert january["imported_at"] == "2026-03-03T07:00:00Z"
    clock.pin(None)
    february = reconcile.import_bill(conn, a_months_worth("2026-02"))
    assert february["usage_lines"] == 1000
    assert february["imported_at"] == clock.now_iso()


def test_an_uploaded_bill_is_kept_on_disk(conn):
    text = bill_text(usage_line())
    path = reconcile.keep_upload(text, "2026-03")
    assert path.parent == config.load().aws_bills_dir
    assert path.name.startswith("upload-2026-03-20260302T090000-") and path.suffix == ".csv"
    assert path.read_text() == text


# -- what we expect -----------------------------------------------------------


def test_expected_lines_follow_the_costing_rule(conn, account, aws, priced):
    commitments.purchase(conn, "g5.xlarge", 2, "0.60", "2026-03", "2026-03")
    pair = run_job(conn, aws, account, "2026-03-05 10:00:00", 5400, gpu_count=2)
    blip = run_job(conn, aws, account, "2026-03-06 10:00:00", 20)
    run_job(conn, aws, account, "2026-04-06 10:00:00", 3600)
    first, second, short, fee = reconcile.expected_lines(conn, 2026, 3)
    # Three instance-hours, two of them reserved: 1.20 + 1.006, split evenly.
    assert (first["job_id"], second["job_id"]) == (pair.id, pair.id)
    assert (first["billed_seconds"], first["amount"]) == (5400, D("1.103000"))
    assert first["rate"] == D("0.735333")
    assert second["amount"] == D("1.103000")
    assert (first["start"], first["end"]) == ("2026-03-05T10:00:00Z", "2026-03-05T11:30:00Z")
    assert first["zone"] == jobs.get(conn, pair.id).aws_az
    # Twenty seconds are billed as sixty, on demand.
    assert (short["job_id"], short["billed_seconds"], short["amount"]) == (blip.id, 60, D("0.016767"))
    assert (fee["line_type"], fee["instance_type"]) == ("CommitmentFee", "g5.xlarge")
    assert (fee["billed_seconds"], fee["amount"], fee["rate"]) == (0, 0, D("0.600000"))
    assert (fee["start"], fee["end"]) == ("2026-03-01T00:00:00Z", "2026-04-01T00:00:00Z")


def test_expected_lines_leave_out_usage_with_no_price(conn, account, aws, fleet):
    run_job(conn, aws, account, "2026-03-05 10:00:00", 3600)
    assert reconcile.expected_lines(conn, 2026, 3) == []


def test_expected_lines_agree_with_job_costs(conn, account, aws, priced):
    commitments.purchase(conn, "g5.xlarge", 3, "0.60", "2026-03", "2026-03")
    commitments.purchase(conn, "p5.4xlarge", 2, "4.00", "2026-03", "2026-03")
    run_job(conn, aws, account, "2026-03-05 10:00:00", 5400, gpu_count=2)
    run_job(conn, aws, account, "2026-03-05 12:00:00", 20)
    run_job(conn, aws, account, "2026-03-06 10:00:00", 4000, gpu_type="h100", outcome="oom")
    run_job(conn, aws, account, "2026-03-07 10:00:00", 1234, gpu_type="l4", outcome="cancelled")
    close_march()
    job_costs.record_costs(conn)
    per_job = {}
    for line in reconcile.expected_lines(conn, 2026, 3):
        if line["line_type"] == "Usage":
            per_job[line["job_id"]] = per_job.get(line["job_id"], 0) + line["amount"]
    booked = {c["job_id"]: c["aws_cost_usd"] for c in job_costs.list_costs(conn)}
    assert len(booked) == 4
    assert {job_id: amount.quantize(D("0.01")) for job_id, amount in per_job.items()} == booked
    fees = {
        line["instance_type"]: line["amount"]
        for line in reconcile.expected_lines(conn, 2026, 3)
        if line["line_type"] == "CommitmentFee"
    }
    assert fees == {"g5.xlarge": 0, "p5.4xlarge": D("3.555556")}
    assert commitments.unused_by_instance_type(conn, 2026, 3) == {
        "g5.xlarge": 0, "p5.4xlarge": D("3.56"),
    }


# -- reconciling --------------------------------------------------------------


def test_our_own_bill_reconciles(conn, march):
    run = reconciled(conn, our_bill(conn))
    assert run["status"] == "reconciled"
    assert counts(run) == (7, 0, 0, 0)
    assert (run["billed_usd"], run["booked_usd"], run["difference_usd"]) == (
        D("7.06"), D("7.06"), 0,
    )
    assert run["created_at"] == "2026-04-01T06:00:00Z"
    items = reconcile.items(conn, run["id"])
    assert {item["status"] for item in items} == {"matched"}
    assert reconcile.items(conn, run["id"], findings_only=True) == []
    assert items[-1]["billed_usd"] == items[-1]["expected_usd"] == D("1.006000")
    assert events.history(conn, "reconcile.completed")[-1]["payload"] == {
        "month": "2026-03", "run_id": run["id"], "status": "reconciled", "matched": 7,
        "missing_on_ours": 0, "missing_on_theirs": 0, "drifted": 0, "difference_usd": "0.00",
    }
    assert notices(conn) == []
    assert reconcile.latest(conn, "2026-03")["id"] == run["id"]


def test_a_month_with_a_commitment_reconciles(conn, account, aws, priced):
    commitments.purchase(conn, "g5.xlarge", 4, "0.60", "2026-03", "2026-03")
    commitments.purchase(conn, "p5.4xlarge", 10, "4.00", "2026-03", "2026-03")
    run_job(conn, aws, account, "2026-03-05 10:00:00", 3 * 3600, gpu_count=2)
    run_job(conn, aws, account, "2026-03-06 10:00:00", 3600, gpu_type="h100")
    close_march()
    run = reconciled(conn, our_bill(conn))
    assert (run["status"], counts(run)) == ("reconciled", (5, 0, 0, 0))
    # 4 x 0.60 + 2 x 1.006, then 4.00, then nine idle p5 hours.
    assert run["booked_usd"] == D("4.41") + D("4.00") + D("36.00")
    kinds = [item["kind"] for item in reconcile.items(conn, run["id"])]
    assert kinds == ["instance"] * 3 + ["commitment"] * 2


def test_a_line_we_have_no_instance_for(conn, march):
    run = reconciled(conn, our_bill(conn) + usage_line() + "\n")
    assert (run["status"], counts(run)) == ("discrepancies", (7, 1, 0, 0))
    assert run["difference_usd"] == D("2.01")
    (finding,) = reconcile.items(conn, run["id"], findings_only=True)
    assert (finding["status"], finding["aws_instance_id"], finding["job_id"]) == (
        "missing_on_ours", GHOST, None,
    )
    assert (finding["billed_usd"], finding["expected_usd"]) == (D("2.012000"), None)
    assert reconcile.items(conn, run["id"], "missing_on_ours") == [finding]


def test_an_instance_the_bill_leaves_out(conn, march):
    dropped = jobs.instances(conn, march[0].id)[0]["aws_instance_id"]
    run = reconciled(
        conn, our_bill(conn, lambda line: None if line["instance_id"] == dropped else line)
    )
    assert (run["status"], counts(run)) == ("discrepancies", (6, 0, 1, 0))
    assert run["difference_usd"] == D("-1.01")
    (finding,) = reconcile.items(conn, run["id"], "missing_on_theirs")
    assert (finding["aws_instance_id"], finding["job_id"]) == (dropped, march[0].id)
    assert (finding["billed_seconds"], finding["expected_seconds"]) == (None, 3600)


@pytest.mark.parametrize(
    "extra, status, drifted, difference",
    [
        ("0.003", "reconciled", 0, "0.00"),  # 1.009 still books as 1.01
        ("0.010", "discrepancies", 0, "0.01"),  # a cent is tolerated on the line, not in the total
        ("0.011", "discrepancies", 1, "0.01"),
        ("-0.500", "discrepancies", 1, "-0.50"),
    ],
)
def test_amounts_may_differ_by_a_cent_and_no_more(conn, march, extra, status, drifted, difference):
    target = jobs.instances(conn, march[1].id)[0]["aws_instance_id"]

    def nudge(line):
        if line["instance_id"] == target:
            return dict(line, amount=line["amount"] + D(extra))
        return line

    run = reconciled(conn, our_bill(conn, nudge))
    assert (run["status"], run["drifted"], run["difference_usd"]) == (status, drifted, D(difference))
    if drifted:
        (finding,) = reconcile.items(conn, run["id"], "drift")
        assert finding["difference_usd"] == D(extra)


def test_commitment_fees_are_reconciled_too(conn, account, aws, priced):
    commitments.purchase(conn, "g5.xlarge", 4, "0.60", "2026-03", "2026-03")
    run_job(conn, aws, account, "2026-03-05 10:00:00", 3600)
    close_march()

    def no_fee(line):
        return None if line["line_type"] == "CommitmentFee" else line

    run = reconciled(conn, our_bill(conn, no_fee))
    assert (run["status"], counts(run)) == ("discrepancies", (1, 0, 1, 0))
    assert run["difference_usd"] == D("-1.80")
    (finding,) = reconcile.items(conn, run["id"], findings_only=True)
    assert (finding["kind"], finding["instance_type"], finding["aws_instance_id"]) == (
        "commitment", "g5.xlarge", None,
    )
    run = reconciled(
        conn, our_bill(conn) + "CommitmentFee,,p5.4xlarge,,2026-03-01T00:00:00Z,"
        "2026-04-01T00:00:00Z,3600,4.0,4.0\n"
    )
    assert counts(run) == (2, 1, 0, 0)


def test_legacy_costing_does_not_reconcile_with_a_reserved_month(
    conn, account, aws, priced, monkeypatch
):
    commitments.purchase(conn, "g5.xlarge", 4, "0.60", "2026-03", "2026-03")
    run_job(conn, aws, account, "2026-03-05 10:00:00", 3600)
    close_march()
    text = our_bill(conn)
    monkeypatch.setenv("PLENTIFUL_LEGACY_COSTING", "1")
    run = reconciled(conn, text)
    # Every line matches what AWS should bill; it is our books that are on-demand.
    assert (run["status"], counts(run)) == ("discrepancies", (2, 0, 0, 0))
    assert (run["billed_usd"], run["booked_usd"]) == (D("2.40"), D("1.01"))


def test_runs_accumulate_and_the_latest_wins(conn, march):
    with pytest.raises(reconcile.BillNotFound):
        reconcile.run(conn, 2026, 3)
    reconcile.import_bill(conn, our_bill(conn) + usage_line() + "\n")
    with pytest.raises(reconcile.ReconcileError, match="has not been reconciled"):
        reconcile.latest(conn, "2026-03")
    first = reconcile.run(conn, 2026, 3)
    second = reconcile.run(conn, 2026, 3)
    assert [run["id"] for run in reconcile.runs(conn, "2026-03")] == [first["id"], second["id"]]
    assert reconcile.latest(conn, "2026-03")["id"] == second["id"]
    assert reconcile.runs(conn, "2026-02") == []
    with pytest.raises(reconcile.ReconcileError, match="unknown status"):
        reconcile.items(conn, first["id"], "lost")


# -- telling operations -------------------------------------------------------


def test_discrepancies_email_operations(conn, march):
    dropped = jobs.instances(conn, march[0].id)[0]["aws_instance_id"]
    run = reconciled(
        conn, our_bill(conn, lambda line: None if line["instance_id"] == dropped else line)
    )
    (notice,) = notices(conn)
    assert notice["recipient"] == config.load().ops_email
    assert notice["subject"] == "[ops] The AWS bill for 2026-03 does not reconcile"
    assert f"Run {run['id']}: 6 lines matched, 0 are on the bill" in notice["body"]
    assert "The bill is $-1.01 away from our job costs" in notice["body"]
    assert f"Instances to look at: {dropped}" in notice["body"]
    payload = events.history(conn, "reconcile.discrepancies")[-1]["payload"]
    assert (payload["suspects"], payload["instances"]) == (1, [dropped])


def test_the_notice_names_the_instance_we_never_ran(conn, march):
    """Keep notice examples sorted and capped while reporting every suspect."""
    singles = {jobs.instances(conn, job.id)[0]["aws_instance_id"] for job in march[:5]}

    def overcharge(line):
        if line["instance_id"] in singles:
            return dict(line, amount=line["amount"] + 1)
        return line

    run = reconciled(conn, our_bill(conn, overcharge) + usage_line() + "\n")
    assert counts(run) == (2, 1, 0, 5)
    (notice,) = notices(conn)
    assert "5 differ by more than a cent" in notice["body"]
    assert GHOST in notice["body"]
    payload = events.history(conn, "reconcile.discrepancies")[-1]["payload"]
    assert payload["suspects"] == 6
    assert payload["instances"] == sorted(singles | {GHOST})[:reconcile.EXAMPLES]
