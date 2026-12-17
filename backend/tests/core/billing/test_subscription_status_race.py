from core.billing.external.stripe.subscription_status import should_skip_stale_status_write


def test_incomplete_does_not_overwrite_active():
    assert should_skip_stale_status_write("active", "incomplete") is True
    assert should_skip_stale_status_write("trialing", "incomplete") is True
    assert should_skip_stale_status_write("past_due", "incomplete") is True
    assert should_skip_stale_status_write("active", "unknown") is True


def test_live_status_can_replace_incomplete():
    assert should_skip_stale_status_write("incomplete", "active") is False
    assert should_skip_stale_status_write(None, "incomplete") is False
    assert should_skip_stale_status_write("incomplete", "incomplete") is False


def test_terminal_status_can_replace_active():
    assert should_skip_stale_status_write("active", "canceled") is False
    assert should_skip_stale_status_write("active", "unpaid") is False
    assert should_skip_stale_status_write("active", "past_due") is False
