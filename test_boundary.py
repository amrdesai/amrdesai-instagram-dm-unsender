"""Tests for boundary decision logic."""

from datetime import datetime, timezone

from unsend_service import (
    BOUNDARY_DELETE_BELOW_ANCHOR,
    BOUNDARY_STOP_AT_MARKER,
    MessageAction,
    UnsendConfig,
    UnsendService,
)

MY_ID = 111
OTHER_ID = 222
ANCHOR = "Hello, how are you!"
svc = UnsendService()


def decide(config, item, past_anchor=False):
    action, reason, new_past = svc.decide_action(config, item, past_anchor, MY_ID)
    return action, reason, new_past


def test_stop_at_marker_halts():
    config = UnsendConfig(
        target_username="x",
        boundary_mode=BOUNDARY_STOP_AT_MARKER,
        stop_texts=[ANCHOR],
    )
    action, _, _ = decide(config, {"text": ANCHOR, "user_id": OTHER_ID})
    assert action == MessageAction.HALT_MARKER


def test_skip_list_continues():
    config = UnsendConfig(
        target_username="x",
        boundary_mode=BOUNDARY_STOP_AT_MARKER,
        stop_texts=["never hit"],
        skip_texts=[ANCHOR],
    )
    action, reason, _ = decide(config, {"text": ANCHOR, "user_id": MY_ID})
    assert action == MessageAction.SKIP
    assert "skip list" in reason


def test_delete_below_anchor_phases():
    config = UnsendConfig(
        target_username="x",
        boundary_mode=BOUNDARY_DELETE_BELOW_ANCHOR,
        anchor_text=ANCHOR,
    )
    action1, reason1, past1 = decide(config, {"text": "recent", "user_id": MY_ID}, False)
    assert action1 == MessageAction.SKIP
    assert "above anchor" in reason1
    assert past1 is False

    action2, reason2, past2 = decide(config, {"text": ANCHOR, "user_id": OTHER_ID}, False)
    assert action2 == MessageAction.SKIP
    assert "ANCHOR" in reason2
    assert past2 is True

    action3, _, _ = decide(config, {"text": "old", "user_id": MY_ID}, True)
    assert action3 == MessageAction.UNSEND


def test_stop_before_date():
    config = UnsendConfig(
        target_username="x",
        stop_texts=[],
        stop_before_date=datetime(2024, 6, 1, tzinfo=timezone.utc),
    )
    ts = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp() * 1_000_000)
    action, reason, _ = decide(config, {"text": "old", "user_id": MY_ID, "timestamp": ts})
    assert action == MessageAction.HALT_DATE
    assert "date" in reason


if __name__ == "__main__":
    test_stop_at_marker_halts()
    test_skip_list_continues()
    test_delete_below_anchor_phases()
    test_stop_before_date()
    print("All boundary tests passed.")
