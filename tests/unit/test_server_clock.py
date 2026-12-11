from datetime import datetime, timezone

import pytest

from algotrade.connectors.server_clock import ServerClock


def test_ny_close_winter_and_summer():
    c = ServerClock("ny_close")
    winter = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)
    summer = datetime(2026, 7, 15, 12, 0, tzinfo=timezone.utc)
    assert c.offset_at(winter).total_seconds() == 2 * 3600
    assert c.offset_at(summer).total_seconds() == 3 * 3600
    for t in (winter, summer):
        assert c.to_utc(c.to_server_epoch(t)) == t


def test_ny_close_midnight_is_5pm_new_york():
    c = ServerClock("ny_close")
    server_midnight = int(datetime(2026, 7, 15, 0, 0, tzinfo=timezone.utc).timestamp())
    assert c.to_utc(server_midnight) == datetime(2026, 7, 14, 21, 0, tzinfo=timezone.utc)  # 17:00 EDT


def test_fixed_and_live():
    t = datetime(2026, 3, 1, tzinfo=timezone.utc)
    assert ServerClock("fixed:+120").to_utc(ServerClock("fixed:+120").to_server_epoch(t)) == t
    live = ServerClock("live")
    with pytest.raises(ValueError):
        live.to_utc(0)
    live.live_offset_s = 3600
    assert live.to_server_epoch(t) == int(t.timestamp()) + 3600


def test_naive_datetime_rejected():
    with pytest.raises(ValueError):
        ServerClock("fixed:0").to_server_epoch(datetime(2026, 1, 1))
