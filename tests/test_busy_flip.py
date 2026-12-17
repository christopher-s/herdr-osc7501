"""Busy flip: OSC 7501 status follows live background work while the model idles.

Run with Hermes's Python: python -m unittest discover -s tests -v.
"""
import unittest
from unittest.mock import patch

from test_plugin import load_plugin


WORKING_SEQ = "\x1b]7501;state=working:app=hermes\x1b\\"
IDLE_SEQ = "\x1b]7501;state=idle:app=hermes\x1b\\"


class BusyFlip(unittest.TestCase):
    """The heartbeat flips idle/done -> working when background work runs."""

    def setUp(self):
        self.plugin = load_plugin()
        self.output = []
        capture = lambda data: self.output.append(data) or True
        patcher = patch.object(self.plugin, "_write", side_effect=capture)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.plugin._reset_busy_flip_for_tests()

    def states(self):
        return [p.decode("utf-8", "replace") for p in self.output
                if p.startswith(b"\x1b]7501;")]

    def seq(self, state):
        self.assertEqual(self.states(), [f"\x1b]7501;state={state}:app=hermes\x1b\\"])

    # --- the flip -----------------------------------------------------------

    def test_idle_flips_to_working_when_background_work_runs(self):
        self.plugin._busy_tick(1, 0, 0)
        self.seq("working")

    def test_done_flips_to_working_when_background_work_runs(self):
        self.plugin._emit("done")
        self.plugin._busy_tick(1, 0, 0)
        self.assertEqual(self.states()[0], "\x1b]7501;state=done:app=hermes\x1b\\")
        self.assertEqual(self.states()[-1], WORKING_SEQ)

    def test_idle_stays_idle_when_no_background_work(self):
        n = len(self.output)
        self.plugin._busy_tick(0, 0, 0)
        self.assertEqual(len(self.output), n)

    def test_flip_reverts_to_idle_when_work_ends(self):
        self.plugin._busy_tick(1, 0, 0)
        self.plugin._busy_tick(0, 0, 0)
        self.assertEqual(self.states(), [WORKING_SEQ, IDLE_SEQ])

    def test_flip_idempotent_while_work_runs(self):
        self.plugin._busy_tick(1, 0, 2)
        n_after_first = len(self.output)
        self.plugin._busy_tick(1, 0, 2)
        self.assertEqual(len(self.output), n_after_first)

    # --- precedence: never overwrite a turn's own states -------------------

    def test_no_flip_when_a_turn_is_running(self):
        self.plugin._emit("working")
        n = len(self.output)
        self.plugin._busy_tick(1, 0, 0)
        self.assertEqual(len(self.output), n)

    def test_no_flip_when_blocked(self):
        self.plugin._emit("blocked", kind="question")
        n = len(self.output)
        self.plugin._busy_tick(1, 0, 0)
        self.assertEqual(len(self.output), n)

    def test_no_flip_when_error(self):
        self.plugin._emit("error")
        n = len(self.output)
        self.plugin._busy_tick(1, 0, 0)
        self.assertEqual(len(self.output), n)

    def test_revert_never_touches_natural_working(self):
        self.plugin._emit("working")
        n = len(self.output)
        self.plugin._busy_tick(0, 0, 0)
        self.assertEqual(len(self.output), n)

    def test_deduped_natural_working_hands_ownership_to_the_turn(self):
        # A new turn starts while our synthetic working record is live: the
        # emit dedupes (same state, no msg), so the turn must take ownership
        # or the next background drain reports idle mid-turn.
        self.plugin._emit("done")
        self.plugin._busy_tick(1, 0, 0)  # synthetic working
        self.plugin._emit("working")     # turn starts; deduped
        self.plugin._busy_tick(0, 0, 0)  # background drains mid-turn
        self.assertEqual(self.states()[-1], WORKING_SEQ)
        self.assertFalse(self.plugin._busy_synthetic)
        # The turn then closes normally on its own state.
        self.plugin._finish_from_result({"final_response": "reply"})
        self.assertTrue(self.states()[-1].startswith("\x1b]7501;state=done"))

    # --- the three counters -------------------------------------------------

    def test_each_counter_flips_on_its_own(self):
        for counts in ((1, 0, 0), (0, 1, 0), (0, 0, 1)):
            with self.subTest(counts=counts):
                self.plugin._reset_busy_flip_for_tests()
                self.output.clear()
                self.plugin._busy_tick(*counts)
                self.assertEqual(self.states(), [WORKING_SEQ])

    def test_flip_is_msg_free(self):
        self.plugin._busy_tick(3, 2, 1)
        self.assertFalse(b"msg=" in self.output[-1])

    # --- snapshot plumbing --------------------------------------------------

    def test_counts_from_snapshot_dict(self):
        snapshot = {"active_background_tasks": 0,
                    "active_background_processes": 2,
                    "active_background_subagents": 0}
        self.plugin._busy_flip_from_snapshot(snapshot)
        self.assertEqual(self.states(), [WORKING_SEQ])

    def test_snapshot_missing_keys_read_as_zero(self):
        self.plugin._busy_flip_from_snapshot({})
        self.assertEqual(self.states(), [])

    def test_counts_from_cli_snapshot(self):
        class Cli:
            def _get_status_bar_snapshot(self):
                return {"active_background_tasks": 0,
                        "active_background_processes": 1,
                        "active_background_subagents": 0}
        self.plugin._busy_tick_cli(Cli())
        self.assertEqual(self.states(), [WORKING_SEQ])

    def test_cli_snapshot_failure_emits_nothing(self):
        class Boom:
            def _get_status_bar_snapshot(self):
                raise RuntimeError("no bar")
        n = len(self.output)
        self.plugin._busy_tick_cli(Boom())
        self.assertEqual(len(self.output), n)


if __name__ == "__main__":
    unittest.main()
