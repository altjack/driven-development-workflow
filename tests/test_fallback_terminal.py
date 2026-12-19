import tempfile
import unittest
from pathlib import Path

import feature_flow


class TerminalRouteTest(unittest.TestCase):
    def test_route_without_transition_stops_and_is_recorded(self):
        config = feature_flow.load_config()
        route = dict(config["code"]["author"])
        state = {"unit": "code", "author_route": route}
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "review-ledger.md"
            switched = feature_flow.apply_fallback(
                state, "author", config, ledger, "rate_limit"
            )
            text = ledger.read_text()
        self.assertFalse(switched)
        self.assertEqual(state["author_route"], route)
        self.assertEqual(state["fallbacks"][-1]["status"], "needs_user")
        self.assertIn("status: needs_user", text)


if __name__ == "__main__":
    unittest.main()
