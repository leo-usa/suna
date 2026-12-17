"""Keep Stripe subscription status from moving backwards after payment succeeds."""

from typing import Optional

from core.billing import repo as billing_repo
from core.utils.logger import logger

LIVE_SUBSCRIPTION_STATUSES = frozenset({"active", "trialing", "past_due"})
PENDING_SUBSCRIPTION_STATUSES = frozenset({"incomplete", "incomplete_expired", "unknown"})


def should_skip_stale_status_write(
    current_status: Optional[str],
    incoming_status: Optional[str],
) -> bool:
    """Return True when a late incomplete event would overwrite a paid subscription."""
    if not incoming_status:
        return True
    current = (current_status or "").strip().lower()
    incoming = incoming_status.strip().lower()
    return incoming in PENDING_SUBSCRIPTION_STATUSES and current in LIVE_SUBSCRIPTION_STATUSES


async def persist_subscription_status(
    account_id: str,
    incoming_status: Optional[str],
    billing_anchor: Optional[str] = None,
) -> bool:
    """Write status unless a stale incomplete event would clobber a live subscription.

    Returns True when the status was written.
    """
    account = await billing_repo.get_credit_account(account_id) or {}
    current_status = account.get("stripe_subscription_status")
    update_data = {}
    if billing_anchor:
        update_data["billing_cycle_anchor"] = billing_anchor

    if should_skip_stale_status_write(current_status, incoming_status):
        logger.info(
            f"[STATUS] Ignoring stale status '{incoming_status}' for {account_id}; "
            f"keeping '{current_status}'"
        )
        if update_data:
            await billing_repo.update_credit_account(account_id, update_data)
        return False

    if incoming_status:
        update_data["stripe_subscription_status"] = incoming_status
    if update_data:
        await billing_repo.update_credit_account(account_id, update_data)
        return "stripe_subscription_status" in update_data
    return False
