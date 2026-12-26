"""The decision bar of a time: the latest Sunday 23:00 UTC hourly bar whose close is at or before it."""
import pandas as pd

import slowblend


def t(s: str) -> pd.Timestamp:
    return pd.Timestamp(s, tz="UTC")


def test_decision_bar_is_the_latest_sunday_23h_closed():
    assert slowblend.decision_bar(t("2026-06-01 00:00")) == t("2026-05-31 23:00")     # a Monday start
    assert slowblend.decision_bar(t("2026-07-01 00:00")) == t("2026-06-28 23:00")     # a Wednesday start
    assert slowblend.decision_bar(t("2026-11-01 00:00")) == t("2026-10-25 23:00")     # a Sunday start
    assert slowblend.decision_bar(t("2026-11-01 23:59")) == t("2026-10-25 23:00")
    assert slowblend.decision_bar(t("2026-11-02 00:00")) == t("2026-11-01 23:00")
