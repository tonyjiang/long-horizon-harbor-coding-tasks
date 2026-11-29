from datetime import datetime, timezone

from plentiful import clock, config

MOMENT = datetime(2026, 3, 1, tzinfo=timezone.utc)


def test_pinned_directory_sets_the_time():
    clock.unfreeze()
    assert clock.pinned_at() is None
    clock.pin(MOMENT)
    assert (config.load().var_dir / "now").read_text() == "2026-03-01T00:00:00Z\n"
    assert clock.now() == MOMENT
    assert clock.now_iso() == "2026-03-01T00:00:00Z"


def test_unpin_returns_to_the_real_clock():
    clock.unfreeze()
    clock.pin(MOMENT)
    clock.pin(None)
    assert clock.pinned_at() is None
    assert clock.now() > MOMENT


def test_freeze_wins_over_pin():
    clock.pin(MOMENT)
    assert clock.now() == datetime(2026, 3, 2, 9, 0, tzinfo=timezone.utc)
