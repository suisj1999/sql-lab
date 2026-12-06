"""The contract between the JSON endpoints and the streamed ones.

The frontend parses both, so the payload the JSON endpoint returns and the
payload carried by the SSE ``done`` event have to be the same. That used
to be kept by copying the payload builder into two places; now both call
one ``finalize``, and these tests are the proof that it holds.
"""

from __future__ import annotations

import unittest
from unittest import mock

from sql_lab.api import actions
from sql_lab.api.errors import ApiError, error_body
from sql_lab.api.target import Target

MODEL_TEXT = (
    "Here is the query.\n\n"
    "```sql\n"
    "SELECT id, name FROM public.company\n"
    "```\n\n"
    "**Tables used**:\n"
    "- public.company — the company table\n"
)

OPTIMIZE_TEXT = (
    "**Diagnosis**:\n"
    "1. [severity: low] missing index\n\n"
    "**Rewritten SQL**:\n\n"
    "```sql\n"
    "SELECT id FROM public.company\n"
    "```\n"
)

PLAIN_TEXT = "**What this SQL does**:\n- It lists the companies.\n"


class FakeDialect:
    """A dialect that answers introspection with an empty schema."""

    def introspect(self, conn, database, schema=None):
        """Return no tables."""
        return []


def target():
    """Return a target that needs no database."""
    return Target(
        connection={"kind": "postgres", "database": "db"},
        dialect=FakeDialect(),
        database="db",
    )


class ActionContract(unittest.TestCase):
    """The JSON payload and the streamed payload have to be identical."""

    def setUp(self):
        patcher = mock.patch.object(actions, "resolve_target", return_value=target())
        patcher.start()
        self.addCleanup(patcher.stop)

    def json_payload(self, name, payload, text):
        """Run an action the non-streaming way and return its payload."""
        with mock.patch.object(actions, "complete", return_value=text):
            return actions.run_action(actions.ACTIONS[name], payload)

    def stream_payload(self, name, payload, text):
        """Run an action the streaming way and return its events."""
        with mock.patch.object(actions, "stream_complete", return_value=iter([text])):
            return list(actions.stream_events(actions.ACTIONS[name], payload))

    def done_event(self, name, payload, text):
        """Return the payload of the streamed ``done`` event."""
        events = self.stream_payload(name, payload, text)
        kinds = [kind for kind, _ in events]
        self.assertIn("done", kinds)
        return events[-1][1]

    def assert_same(self, name, payload, text):
        """Assert the two paths produce the same payload."""
        self.assertEqual(self.json_payload(name, payload, text),
                         self.done_event(name, payload, text))

    def test_generate_payloads_match(self):
        payload = {"conn_id": "c", "database": "db", "question": "list companies"}
        self.assert_same("generate", payload, MODEL_TEXT)

    def test_optimize_payloads_match(self):
        payload = {"conn_id": "c", "database": "db", "sql": "SELECT * FROM company"}
        self.assert_same("optimize", payload, OPTIMIZE_TEXT)

    def test_explain_payloads_match(self):
        payload = {"conn_id": "c", "database": "db", "sql": "SELECT * FROM company"}
        self.assert_same("explain", payload, PLAIN_TEXT)

    def test_generate_reports_the_tables_it_used(self):
        payload = {"conn_id": "c", "database": "db", "question": "list companies"}
        body = self.json_payload("generate", payload, MODEL_TEXT)
        self.assertEqual(body["used_tables"], ["public.company"])

    def test_optimize_without_a_rewrite_keeps_the_original_sql(self):
        payload = {"conn_id": "c", "database": "db", "sql": "SELECT 1"}
        body = self.json_payload("optimize", payload, "No rewrite needed.\n")
        self.assertFalse(body["rewritten"])
        self.assertEqual(body["sql"], "SELECT 1")

    def test_the_streamed_text_is_stripped_like_the_direct_one(self):
        payload = {"conn_id": "c", "database": "db", "sql": "SELECT 1"}
        text = "\n  " + PLAIN_TEXT + "  \n"
        self.assertEqual(self.json_payload("explain", payload, text)["report"],
                         self.done_event("explain", payload, text)["report"])
        self.assertEqual(self.json_payload("explain", payload, text)["report"],
                         PLAIN_TEXT.strip())


class ErrorContract(unittest.TestCase):
    """A failure has to be reported the same way by both paths."""

    def setUp(self):
        patcher = mock.patch.object(actions, "resolve_target", return_value=target())
        patcher.start()
        self.addCleanup(patcher.stop)

    def error_event(self, name, payload):
        """Return the body of the streamed ``error`` event."""
        with mock.patch.object(actions, "stream_complete", return_value=iter([])):
            events = list(actions.stream_events(actions.ACTIONS[name], payload))
        self.assertEqual(events[-1][0], "error")
        return events[-1][1]

    def test_a_missing_requirement_is_reported_identically(self):
        payload = {"conn_id": "c", "database": "db", "question": ""}
        with self.assertRaises(ApiError) as caught:
            actions.run_action(actions.ACTIONS["generate"], payload)
        self.assertEqual(error_body(caught.exception),
                         self.error_event("generate", payload))

    def test_a_missing_statement_is_reported_identically(self):
        payload = {"conn_id": "c", "database": "db", "sql": "  "}
        with self.assertRaises(ApiError) as caught:
            actions.run_action(actions.ACTIONS["optimize"], payload)
        self.assertEqual(error_body(caught.exception),
                         self.error_event("optimize", payload))

    def test_unparseable_sql_is_reported_identically(self):
        payload = {"conn_id": "c", "database": "db", "question": "list companies"}
        text = "I am afraid I cannot do that."
        with mock.patch.object(actions, "complete", return_value=text):
            with self.assertRaises(ApiError) as caught:
                actions.run_action(actions.ACTIONS["generate"], payload)
        with mock.patch.object(actions, "stream_complete", return_value=iter([text])):
            events = list(actions.stream_events(actions.ACTIONS["generate"], payload))
        self.assertEqual(events[-1][0], "error")
        self.assertEqual(error_body(caught.exception), events[-1][1])

    def test_the_error_body_carries_a_code(self):
        payload = {"conn_id": "c", "database": "db", "question": ""}
        body = self.error_event("generate", payload)
        self.assertEqual(body["code"], "bad_request")
        self.assertIn("error", body)


class RouteTable(unittest.TestCase):
    """The route table and the stream table cover what the frontend calls."""

    def test_the_documented_endpoints_are_registered(self):
        from sql_lab.api.routes import ROUTES, STREAM_ROUTES
        for path in ("/api/connections", "/api/settings", "/api/databases",
                     "/api/health", "/api/schema", "/api/run", "/api/plan",
                     "/api/generate", "/api/optimize", "/api/explain"):
            self.assertTrue(any(key[1] == path for key in ROUTES), path)
        self.assertEqual(sorted(STREAM_ROUTES), [
            "/api/explain/stream",
            "/api/generate/stream",
            "/api/optimize/stream",
        ])

    def test_an_unknown_route_is_a_404(self):
        from sql_lab.api.routes import handle_api
        with self.assertRaises(ApiError) as caught:
            handle_api("/api/nope", "GET", {}, {})
        self.assertEqual(caught.exception.status, 404)
        self.assertIn("Unknown endpoint", caught.exception.message)

    def test_a_stream_path_is_not_served_over_get(self):
        from sql_lab.api.routes import handle_api
        with self.assertRaises(ApiError) as caught:
            handle_api("/api/generate/stream", "GET", {}, {})
        self.assertEqual(caught.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
