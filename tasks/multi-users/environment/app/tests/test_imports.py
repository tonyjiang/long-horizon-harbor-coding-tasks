from decimal import Decimal as D

import pytest

from plentiful import events, imports, jobs, quota
from plentiful.costs import aws_prices

QUOTA_CSV = "gpu_type,quota\na10g,16\nl4,12\nh100,4\n"
PRICES_CSV = (
    "instance_type,usd_per_hour,effective_from\n"
    "g5.xlarge,1.006,2026-01-01\n"
    "g6.xlarge,$0.8048,2026-01-01T00:00:00Z\n"
    "p5.4xlarge,6.88,\n"
)


def problems(result):
    return [str(error) for error in result.errors]


# -- quota ------------------------------------------------------------------


def test_import_quota(conn):
    result = imports.run(conn, "quota", QUOTA_CSV, source="quota.csv")
    assert (result.ok, result.rows, result.imported, result.dry_run) == (True, 3, 3, False)
    assert {q.gpu_type: q.quota for q in quota.snapshot(conn)} == {"a10g": 16, "l4": 12, "h100": 4}
    (event,) = events.history(conn, "import.completed")
    assert event["payload"] == {"kind": "quota", "rows": 3, "source": "quota.csv"}


def test_dry_run_checks_everything_and_keeps_nothing(conn):
    result = imports.run(conn, "quota", QUOTA_CSV, dry_run=True)
    assert (result.ok, result.rows, result.imported) == (True, 3, 0)
    assert quota.get(conn, "a10g").quota == 0
    assert events.history(conn) == []


def test_one_bad_row_rejects_the_whole_file(conn):
    result = imports.run(conn, "quota", "gpu_type,quota\na10g,16\nv100,2\nl4,many\nh100,-1\n")
    assert not result.ok
    assert (result.rows, result.imported) == (4, 0)
    assert problems(result) == [
        "line 3, gpu_type: unknown gpu type: 'v100'",
        "line 4, quota: not a whole number: 'many'",
        "line 5, quota: cannot be negative",
    ]
    assert quota.get(conn, "a10g").quota == 0
    assert events.history(conn) == []


def test_errors_from_applying_a_row_are_row_errors(conn, account, aws, fleet):
    job = jobs.submit(conn, account.id, "train", "a10g", 4)
    jobs.start(conn, job.id, aws)
    result = imports.run(conn, "quota", "gpu_type,quota\nl4,9\na10g,2\n")
    assert problems(result) == ["line 3: cannot set a10g quota to 2: 4 in use"]
    assert quota.get(conn, "l4").quota == 4
    assert imports.run(conn, "quota", "gpu_type,quota\nl4,9\na10g,2\n", dry_run=True).errors


def test_missing_and_empty_cells(conn):
    result = imports.run(conn, "quota", "gpu_type,quota\na10g\n,5\n\nl4,3,extra\n")
    assert problems(result) == [
        "line 2, quota: value is required",
        "line 3, gpu_type: value is required",
        "line 5: expected 2 cells, got 3",
    ]


def test_repeated_rows_are_rejected(conn):
    result = imports.run(conn, "quota", "gpu_type,quota\na10g,4\nl4,2\na10g,8\n")
    assert problems(result) == ["line 4: repeats line 2"]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("gpu_type\na10g\n", ["line 1, quota: column is missing"]),
        ("gpu_type,quota,region\na10g,1,us\n", ["line 1, region: unknown column"]),
        ("gpu_type,quota,quota\na10g,1,1\n", ["line 1: a column appears twice"]),
        ("gpu_type,quota\n", ["line 1: the file has no rows"]),
        ("", ["line 1, gpu_type: column is missing", "line 1, quota: column is missing"]),
    ],
)
def test_bad_files(conn, text, expected):
    assert problems(imports.run(conn, "quota", text)) == expected


def test_header_is_case_and_space_insensitive(conn):
    assert imports.run(conn, "quota", " GPU_Type , Quota \n a10g , 5 \n").imported == 1
    assert quota.get(conn, "a10g").quota == 5


def test_unknown_import_kind(conn):
    with pytest.raises(ValueError, match="unknown import: 'rates'; use one of quota, aws_prices"):
        imports.run(conn, "rates", "gpu_type,usd_per_gpu_hour\n")


# -- AWS price sheet --------------------------------------------------------


def test_import_aws_prices(conn):
    result = imports.run(conn, "aws_prices", PRICES_CSV)
    assert (result.ok, result.imported) == (True, 3)
    prices = {p["instance_type"]: p for p in aws_prices.price_list(conn)}
    assert prices["g5.xlarge"]["usd_per_hour"] == D("1.0060")
    assert prices["g5.xlarge"]["effective_from"] == "2026-01-01T00:00:00Z"
    assert prices["g6.xlarge"]["usd_per_hour"] == D("0.8048")
    assert prices["p5.4xlarge"]["effective_from"] == "2026-03-02T09:00:00Z"


def test_aws_prices_effective_from_column_is_optional(conn):
    result = imports.run(conn, "aws_prices", "instance_type,usd_per_hour\ng5.xlarge,1.10\n")
    assert result.imported == 1
    assert aws_prices.on_demand_price_at(conn, "g5.xlarge")["usd_per_hour"] == D("1.1000")


def test_aws_price_changes_keep_history(conn):
    imports.run(conn, "aws_prices", PRICES_CSV)
    later = "instance_type,usd_per_hour,effective_from\ng5.xlarge,1.10,2026-02-15\n"
    assert imports.run(conn, "aws_prices", later).ok
    history = aws_prices.history(conn, "g5.xlarge")
    assert [(h["usd_per_hour"], h["effective_until"]) for h in history] == [
        (D("1.0060"), "2026-02-15T00:00:00Z"),
        (D("1.1000"), None),
    ]


def test_bad_aws_prices(conn):
    text = (
        "instance_type,usd_per_hour,effective_from\n"
        "g5.xlarge,free,2026-01-01\n"
        "m5.large,0.096,2026-01-01\n"
        "g6.xlarge,0,2026-01-01\n"
        "p5.4xlarge,6.88,January\n"
        "g5.xlarge,1.006,2026-02-01\n"
        "g5.xlarge,1.10,2026-02-01T00:00:00Z\n"
    )
    result = imports.run(conn, "aws_prices", text)
    assert problems(result) == [
        "line 2, usd_per_hour: not a dollar amount: 'free'",
        "line 3, instance_type: unknown EC2 instance type: 'm5.large'",
        "line 4, usd_per_hour: price must be positive, got 0.0000",
        "line 5, effective_from: not a date or UTC timestamp: 'January'",
        "line 7: repeats line 6",
    ]
    assert aws_prices.price_list(conn) == []


def test_run_file_reads_a_file_with_a_byte_order_mark(conn, tmp_path):
    path = tmp_path / "quota.csv"
    path.write_bytes(b"\xef\xbb\xbf" + QUOTA_CSV.replace("\n", "\r\n").encode())
    result = imports.run_file(conn, "quota", path)
    assert result.imported == 3
    assert events.history(conn, "import.completed")[0]["payload"]["source"] == str(path)
