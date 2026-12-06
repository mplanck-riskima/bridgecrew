"""Ticket dispatch to Discord (stub; Task 5 provides the real implementation)."""
import logging

log = logging.getLogger(__name__)


def schedule_dispatch(ticket_id: str) -> None:
    log.info("schedule_dispatch called for ticket %s (stub)", ticket_id)
