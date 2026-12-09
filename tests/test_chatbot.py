from fha.desk.chatbot import ask, check, rules_route, ticket_rows


class Capture:
    def __init__(self):
        self.sql, self.params = "", ()

    def execute(self, sql, params=()):
        self.sql, self.params = sql, params
        return self

    def fetchall(self):
        return []


def test_ticket_query_always_carries_the_role_filter():
    conn = Capture()
    ticket_rows(conn, {"id": 7, "role": "ops"}, {"status": ["Pending review"], "overdue_only": True, "mine_only": False, "job_no": ""}, 120)
    assert "(t.assigned_to is null or t.assigned_to = %s)" in conn.sql and 7 in conn.params
    ticket_rows(conn, {"id": 9, "role": "admin"}, {}, 120)
    assert "where false" in conn.sql


def test_admin_gets_no_tickets_from_the_assistant():
    result = ask(Capture(), {"id": 9, "role": "admin"}, "Which tickets are overdue?", None, "m", None, 120)
    assert result.sources == [] and result.how == "search only"


def test_rules_route_without_ai():
    route = rules_route("Which of my tickets are overdue?")
    assert route["use_tickets"] and route["overdue_only"] and route["mine_only"] and not route["use_knowledge"]
    route = rules_route("Who pays storage during a customs exam?")
    assert route["use_knowledge"] and not route["use_tickets"]


def test_answer_checks():
    sources = {"P1": {}, "T4": {}}
    assert check({"answer": "Ticket 4 waits [T4], see [P1].", "sources": ["T4"]}, sources) == []
    assert check({"answer": "See [T99].", "sources": []}, sources)
    assert check({"answer": "Call [PHONE_0003] [T4].", "sources": ["T4"]}, sources)
