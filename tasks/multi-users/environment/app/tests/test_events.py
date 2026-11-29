from plentiful import events


def test_emit_writes_to_log(conn):
    events.emit(conn, "quota.changed", {"gpu_type": "l4", "old": 0, "new": 4})
    conn.commit()
    (entry,) = events.history(conn, "quota.changed")
    assert entry["payload"] == {"gpu_type": "l4", "old": 0, "new": 4}


def test_handlers_match_exact_prefix_and_wildcard(conn):
    seen = []
    events.subscribe("job.failed", lambda c, n, p: seen.append("exact"))
    events.subscribe("job.*", lambda c, n, p: seen.append("prefix"))
    events.subscribe("*", lambda c, n, p: seen.append("all"))
    events.subscribe("job.started", lambda c, n, p: seen.append("other"))
    events.emit(conn, "job.failed", {})
    assert seen == ["exact", "prefix", "all"]


def test_nested_prefix(conn):
    seen = []
    events.subscribe("aws.*", lambda c, n, p: seen.append("aws"))
    events.subscribe("aws.instance.*", lambda c, n, p: seen.append("instance"))
    events.emit(conn, "aws.instance.lost", {})
    assert seen == ["instance", "aws"]


def test_broken_handler_does_not_stop_others(conn):
    seen = []

    def broken(c, n, p):
        raise RuntimeError("nope")

    events.subscribe("job.started", broken)
    events.subscribe("job.started", lambda c, n, p: seen.append(p["job_id"]))
    events.emit(conn, "job.started", {"job_id": 7})
    assert seen == [7]


def test_history_is_oldest_first_and_limited(conn):
    for i in range(5):
        events.emit(conn, "job.submitted", {"job_id": i})
    ids = [e["payload"]["job_id"] for e in events.history(conn, "job.submitted", limit=3)]
    assert ids == [2, 3, 4]
