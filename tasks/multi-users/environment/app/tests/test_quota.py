import pytest

from plentiful import gpu, quota


def test_unset_quota_reads_as_zero(conn):
    q = quota.get(conn, "h100")
    assert (q.quota, q.in_use, q.available) == (0, 0, 0)


def test_unknown_gpu_type(conn):
    with pytest.raises(gpu.UnknownGpuType):
        quota.get(conn, "tpu")


def test_reserve_and_release(conn, fleet):
    assert quota.reserve(conn, "a10g", 5)
    assert quota.available(conn, "a10g") == 3
    quota.release(conn, "a10g", 2)
    assert quota.get(conn, "a10g").in_use == 3


def test_reserve_refuses_when_short(conn, fleet):
    assert quota.reserve(conn, "h100", 2)
    assert not quota.reserve(conn, "h100", 1)
    assert quota.get(conn, "h100").in_use == 2


def test_reserve_without_quota_row_refuses(conn):
    assert not quota.reserve(conn, "l4", 1)


def test_release_more_than_held_is_an_error(conn, fleet):
    quota.reserve(conn, "l4", 1)
    with pytest.raises(quota.QuotaError):
        quota.release(conn, "l4", 2)
    assert quota.get(conn, "l4").in_use == 1


def test_set_quota_keeps_in_use(conn, fleet):
    quota.reserve(conn, "a10g", 3)
    assert quota.set_quota(conn, "a10g", 12).in_use == 3


def test_cannot_shrink_quota_below_in_use(conn, fleet):
    quota.reserve(conn, "a10g", 6)
    with pytest.raises(quota.QuotaError):
        quota.set_quota(conn, "a10g", 5)


def test_snapshot_lists_every_gpu_type(conn, fleet):
    assert [q.gpu_type for q in quota.snapshot(conn)] == ["a10g", "h100", "l4"]
