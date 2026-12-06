from app.models.ticket import Reporter, Ticket, TicketStatus


def test_ticket_defaults_to_new_with_empty_history():
    t = Ticket(
        project_id="p",
        title="t",
        body="b",
        reporter=Reporter(phone="1"),
        source_type="dm",
        source_id="1",
    )
    assert t.status == "new"
    assert t.history == []


def test_status_values():
    assert {s.value for s in TicketStatus} == {
        "backlog",
        "new",
        "triaged",
        "in_progress",
        "waiting_owner",
        "resolved",
        "closed",
    }
    assert len(list(TicketStatus)) == 7
