import json

import pytest

from plentiful import clock, reports
from plentiful.reports import definitions, engine
from plentiful.reports.render import _text
from plentiful.reports.columns import apply, coerce

from billing_helpers import at, run_job
from reports_support import D, values


def raw(**overrides):
    """A small valid definition over jobs and accounts."""
    base = {
        "name": "jobs_by_account",
        "title": "Jobs by account",
        "params": {
            "start": {"type": "date", "default": "today-7d"},
            "status": {"type": "text", "choices": ["succeeded", "failed"]},
            "min_gpus": {"type": "int", "default": 1},
        },
        "from": "jobs j",
        "joins": [{"table": "accounts a", "condition": "a.id = j.account_id"}],
        "where": [
            "j.submitted_at >= :start",
            ":status IS NULL OR j.status = :status",
            "j.gpu_count >= :min_gpus",
        ],
        "group_by": ["account"],
        "columns": [
            {"name": "account", "expr": "a.name"},
            {"name": "jobs", "expr": "COUNT(*)", "type": "int"},
            {"name": "ok", "expr": "SUM(j.status = 'succeeded')", "type": "int", "hidden": True},
            {"name": "gpu_seconds", "expr": "SUM(j.gpu_count * 3600)", "type": "seconds"},
            {"name": "gpu_hours", "op": "hours", "of": ["gpu_seconds"], "type": "hours"},
            {"name": "ok_percent", "op": "percent", "of": ["ok", "jobs"], "type": "percent"},
            {"name": "share", "op": "share", "of": ["jobs"], "type": "percent"},
        ],
        "totals": {"label": "ALL", "sum": ["jobs", "ok", "gpu_seconds"]},
        "sort": ["-jobs", "account"],
    }
    base.update(overrides)
    return base


@pytest.fixture
def history(conn, account, aws, fleet):
    """Acme: two succeeded and one failed job. Globex: one succeeded 4-GPU job."""
    from plentiful import accounts

    globex = accounts.create(conn, "Globex", "it@globex.test")
    run_job(conn, aws, account, "2026-02-27 10:00:00", 3600)
    run_job(conn, aws, account, "2026-02-27 12:00:00", 3600, gpu_count=2)
    run_job(conn, aws, account, "2026-02-28 10:00:00", 3600, outcome="oom")
    run_job(conn, aws, globex, "2026-02-28 12:00:00", 3600, gpu_count=4)
    clock.freeze(at("2026-03-02 09:00:00"))


# -- definitions ------------------------------------------------------------


def test_shipped_definitions_all_load():
    assert reports.names() == [
        "aws_spend",
        "budget_burn",
        "capacity_headroom",
        "commitment_utilisation",
        "fleet_utilisation",
        "job_cost_audit",
        "job_outcomes",
        "queue_wait",
        "zone_health",
    ]
    assert [d.name for d in reports.load_all()] == reports.names()


def test_shipped_definitions_match_the_schema(conn):
    for definition in reports.load_all():
        definitions.check_schema(conn, definition)


def test_unknown_report_names_the_choices():
    with pytest.raises(reports.UnknownReport, match="try one of: aws_spend"):
        reports.load("revenue")
    with pytest.raises(reports.UnknownReport):
        reports.load("../definitions")


def test_parse_keeps_the_parts():
    definition = definitions.parse(raw())
    assert (definition.table, definition.alias) == ("jobs", "j")
    assert definition.tables == {"j": "jobs", "a": "accounts"}
    assert [c.name for c in definition.visible_columns] == [
        "account", "jobs", "gpu_seconds", "gpu_hours", "ok_percent", "share",
    ]
    assert definition.column("gpu_hours").of == ("gpu_seconds",)
    assert definition.totals_label == "ALL"


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"title": ""}, "title is required"),
        ({"limit": 5}, "unknown key 'limit'"),
        ({"from": "jobs"}, "expected '<table> <alias>'"),
        ({"joins": [{"table": "accounts a"}]}, "a join needs a table and a condition"),
        ({"joins": [{"table": "accounts j", "condition": "1 = 1"}]}, "share an alias"),
        (
            {"joins": [{"table": "accounts a", "condition": "1 = 1", "type": "outer"}]},
            "unknown type 'outer'",
        ),
        ({"where": ["j.submitted_at >= :since"]}, ":since is not a declared parameter"),
        ({"where": ["u.ended_at IS NULL"]}, "unknown table alias 'u'"),
        ({"group_by": ["gpu_hours"]}, "group_by 'gpu_hours' is not a SQL column"),
        ({"sort": ["-nothing"]}, "sort '-nothing' is not a column"),
        ({"totals": {"sum": ["account"]}}, "totals cannot sum 'account'"),
        ({"totals": {"sum": ["ok_percent"]}}, "totals cannot sum 'ok_percent'"),
        ({"params": {"now": {"type": "date"}}}, "not a usable parameter name"),
        ({"params": {"start": {"type": "week"}}}, "unknown type 'week'"),
        ({"columns": [{"name": "n", "expr": "1", "op": "hours"}]}, "exactly one of"),
        ({"columns": [{"name": "n", "expr": "1", "type": "money"}]}, "unknown type 'money'"),
        ({"columns": [{"name": "n", "expr": "1"}, {"name": "n", "expr": "2"}]}, "defined twice"),
        ({"columns": [{"name": "h", "op": "hours", "of": ["later"]}]}, "not a column defined above"),
        ({"columns": [{"name": "h", "op": "halve", "of": ["x"]}]}, "unknown op 'halve'"),
        (
            {"columns": [{"name": "a", "expr": "1"}, {"name": "h", "op": "hours", "of": ["a"]}]},
            "'a' is not numeric",
        ),
        (
            {"columns": [{"name": "a", "expr": "1", "type": "int"},
                         {"name": "p", "op": "percent", "of": ["a"]}]},
            "op percent takes 2 column",
        ),
        ({"columns": [{"name": "x", "transform": "guess"}]}, "unknown transform 'guess'"),
    ],
)
def test_parse_rejects_bad_definitions(overrides, message):
    with pytest.raises(reports.ReportError, match=message):
        definitions.parse(raw(**overrides))


def test_file_name_must_match_report_name():
    with pytest.raises(reports.ReportError, match="expected 'other'"):
        definitions.parse(raw(), expected_name="other")


def test_check_schema_catches_renamed_columns_and_tables(conn):
    wrong_column = definitions.parse(raw(where=["j.finished_at IS NULL"]))
    with pytest.raises(reports.ReportError, match="jobs has no column 'finished_at'"):
        definitions.check_schema(conn, wrong_column)
    wrong_table = definitions.parse(raw(**{"from": "tasks j"}))
    with pytest.raises(reports.ReportError, match="no such table 'tasks'"):
        definitions.check_schema(conn, wrong_table)


def test_string_literals_are_not_mistaken_for_references():
    definition = definitions.parse(raw(where=["j.name != 'a.b :c'", "j.started_at < '09:00'"]))
    assert len(definition.where) == 2


# -- parameters -------------------------------------------------------------


def test_params_default_relative_to_the_clock():
    params = engine.resolve_params(definitions.parse(raw()))
    assert params == {
        "now": "2026-03-02T09:00:00Z",
        "today": "2026-03-02",
        "start": "2026-02-23",
        "status": None,
        "min_gpus": 1,
    }


def test_params_are_parsed_from_strings():
    definition = definitions.parse(raw())
    given = {"start": "today+1d", "status": "failed", "min_gpus": "4"}
    params = engine.resolve_params(definition, given)
    assert (params["start"], params["status"], params["min_gpus"]) == ("2026-03-03", "failed", 4)
    assert engine.resolve_params(definition, {"start": "2026-01-31"})["start"] == "2026-01-31"


@pytest.mark.parametrize(
    "given, message",
    [
        ({"start": "31/01/2026"}, "start must be a date"),
        ({"start": "2026-02-30"}, "start must be a date"),
        ({"min_gpus": "four"}, "min_gpus must be a int"),
        ({"status": "exploded"}, "status must be one of succeeded, failed"),
        ({"since": "2026-01-01"}, "unknown parameter 'since'"),
    ],
)
def test_bad_params_are_rejected(given, message):
    with pytest.raises(reports.ReportError, match=message):
        engine.resolve_params(definitions.parse(raw()), given)


def test_required_param():
    definition = definitions.parse(raw(params={
        "start": {"type": "date", "required": True}, "status": {}, "min_gpus": {"type": "int"},
    }))
    with pytest.raises(reports.ReportError, match="start is required"):
        engine.resolve_params(definition)


# -- SQL and post-processing ------------------------------------------------


def test_build_sql():
    assert reports.build_sql(definitions.parse(raw())) == (
        "SELECT a.name AS account,\n"
        "       COUNT(*) AS jobs,\n"
        "       SUM(j.status = 'succeeded') AS ok,\n"
        "       SUM(j.gpu_count * 3600) AS gpu_seconds\n"
        "  FROM jobs j\n"
        "  JOIN accounts a ON a.id = j.account_id\n"
        " WHERE (j.submitted_at >= :start)\n"
        "   AND (:status IS NULL OR j.status = :status)\n"
        "   AND (j.gpu_count >= :min_gpus)\n"
        " GROUP BY a.name"
    )


def test_left_join_sql():
    definition = definitions.parse(
        raw(joins=[{"table": "accounts a", "type": "left", "condition": "a.id = j.account_id"}])
    )
    assert "  LEFT JOIN accounts a ON a.id = j.account_id\n" in reports.build_sql(definition)


def test_run_computes_sorts_and_totals(conn, history):
    result = reports.run(conn, definitions.parse(raw()))
    assert [c.name for c in result.columns] == [
        "account", "jobs", "gpu_seconds", "gpu_hours", "ok_percent", "share",
    ]
    assert values(result, "account", "jobs", "gpu_seconds", "gpu_hours", "ok_percent", "share") == [
        ("Acme Robotics", 3, 14400, D("4.00"), D("66.67"), D("75.00")),
        ("Globex", 1, 14400, D("4.00"), D("100.00"), D("25.00")),
        ("ALL", 4, 28800, D("8.00"), D("75.00"), D("100.00")),
    ]
    assert "ok" not in result.rows[0]


def test_run_applies_filters(conn, history):
    definition = definitions.parse(raw())
    failed = reports.run(conn, definition, {"status": "failed"})
    assert values(failed, "account", "jobs", "ok_percent") == [
        ("Acme Robotics", 1, D("0.00")),
        ("ALL", 1, D("0.00")),
    ]
    big = reports.run(conn, definition, {"min_gpus": "2", "start": "2026-02-28"})
    assert [row["account"] for row in big.rows] == ["Globex"]


def test_run_with_no_rows_still_has_totals(conn, history):
    result = reports.run(conn, definitions.parse(raw()), {"start": "2026-03-02"})
    assert result.rows == []
    assert result.totals == {
        "account": "ALL", "jobs": 0, "gpu_seconds": 0, "gpu_hours": D("0.00"),
        "ok_percent": None, "share": None,
    }


def test_sort_puts_missing_values_last(conn, history):
    definition = definitions.parse(raw(sort=["-ok_percent"], totals=None))
    rows = [{"ok_percent": None, "n": 1}, {"ok_percent": D("5"), "n": 2}, {"ok_percent": D("9"), "n": 3}]
    engine._sort(definition, rows)
    assert [row["n"] for row in rows] == [3, 2, 1]
    assert reports.run(conn, definition).totals is None


def test_ops_and_types():
    assert apply("hours", [5400]) == D("1.5")
    assert apply("percent", [1, 0]) is None
    assert apply("sub", [D("5.00"), None]) is None
    assert coerce("usd", "2.005") == D("2.01")
    assert coerce("hours", 1 / 3) == D("0.33")
    assert coerce("int", None, null_is_zero=True) == 0
    assert coerce("percent", None, null_is_zero=True) is None


def test_transform_must_fill_its_columns(conn, history, monkeypatch):
    from plentiful.reports import transforms

    monkeypatch.setitem(transforms.TRANSFORMS, "lazy", lambda conn, rows, params: None)
    columns = raw()["columns"] + [{"name": "extra", "transform": "lazy", "type": "int"}]
    with pytest.raises(reports.ReportError, match="transform lazy did not fill 'extra'"):
        reports.run(conn, definitions.parse(raw(columns=columns)))


# -- rendering --------------------------------------------------------------


def test_render_csv(conn, history):
    result = reports.run(conn, definitions.parse(raw()))
    assert reports.render(result, "csv") == (
        "account,jobs,gpu_seconds,gpu_hours,ok_percent,share\n"
        "Acme Robotics,3,14400,4.00,66.67,75.00\n"
        "Globex,1,14400,4.00,100.00,25.00\n"
        "ALL,4,28800,8.00,75.00,100.00\n"
    )


def test_render_table_aligns_numbers_right(conn, history):
    result = reports.run(conn, definitions.parse(raw()))
    assert reports.render(result).splitlines() == [
        "ACCOUNT        JOBS  GPU_SECONDS  GPU_HOURS  OK_PERCENT   SHARE",
        "-------------  ----  -----------  ---------  ----------  ------",
        "Acme Robotics     3        14400       4.00       66.67   75.00",
        "Globex            1        14400       4.00      100.00   25.00",
        "-------------  ----  -----------  ---------  ----------  ------",
        "ALL               4        28800       8.00       75.00  100.00",
    ]


def test_render_empty_table_and_missing_values(conn, history):
    empty = reports.run(conn, definitions.parse(raw()), {"start": "2026-03-02"})
    assert reports.render(empty).splitlines()[-1] == "(no rows)"
    assert reports.render(empty, "csv").splitlines()[1] == "ALL,0,0,0.00,,"
    assert _text(D("1234567.5"), thousands=True) == "1,234,567.50"


def test_render_json(conn, history):
    result = reports.run(conn, definitions.parse(raw()))
    data = json.loads(reports.render(result, "json"))
    assert data["report"] == "jobs_by_account"
    assert data["params"]["start"] == "2026-02-23"
    assert data["rows"][0] == {
        "account": "Acme Robotics", "jobs": 3, "gpu_seconds": 14400, "gpu_hours": "4.00",
        "ok_percent": "66.67", "share": "75.00",
    }
    assert data["totals"]["jobs"] == 4
