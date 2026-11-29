import tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from rho_bench.orchestration.request_budget import RequestBudget


class AdaptiveCooldown(unittest.TestCase):
    def test_sixty_second_cooldown_and_bounded_recovery(self):
        now = [1000.0]
        with (
            tempfile.TemporaryDirectory() as d,
            patch("rho_bench.orchestration.request_budget.monotonic", lambda: now[0]),
        ):
            budget = RequestBudget(
                4, Path(d) / "budget.json", adaptive=True, recovery_successes=2, recovery_interval=120
            )
            client = budget.client()(Path(d) / "calls")

            def attempt(t, error=None):
                now[0] = t
                ticket = client.before_attempt("agent", {"model": "local"}, 0)
                client.after_attempt(ticket, error=error)
                self.assertEqual(budget.data["active"], 0)

            attempt(1000, "HTTP 429")
            self.assertEqual(budget.data["limit"], 2)
            self.assertEqual(budget.cooldown_until, 1060)
            attempt(1061)
            attempt(1062)
            self.assertEqual(budget.data["limit"], 2)
            attempt(1121, "HTTP 503")
            attempt(1242)
            self.assertEqual(budget.data["limit"], 2)
            attempt(1243)
            self.assertEqual(budget.data["limit"], 3)
            self.assertEqual(budget.data["rate_limit_recoveries"], 1)
            attempt(1244)
            attempt(1245)
            self.assertEqual(budget.data["limit"], 3)
            attempt(1364)
            self.assertEqual(budget.data["limit"], 4)


if __name__ == "__main__":
    unittest.main()
