"""The machine-wide heavy-job lock: one job at a time."""
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "controls"))
import apec_lock


class HeavyLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        previous = os.environ.get("APEC_HEAVY_LOCK")
        os.environ["APEC_HEAVY_LOCK"] = str(Path(self.temp.name) / "heavy.lock")
        self.addCleanup(lambda: os.environ.__setitem__("APEC_HEAVY_LOCK", previous) if previous is not None
                        else os.environ.pop("APEC_HEAVY_LOCK", None))

    def test_second_holder_times_out_while_first_holds(self) -> None:
        with apec_lock.heavy_lock(5, "first") as first:
            self.assertTrue(first)
            start = time.monotonic()
            with apec_lock.heavy_lock(0.5, "second") as second:
                self.assertFalse(second)
            self.assertGreaterEqual(time.monotonic() - start, 0.4)

    def test_second_holder_gets_the_lock_right_after_release(self) -> None:
        got: list[bool] = []

        def second() -> None:
            with apec_lock.heavy_lock(10, "second") as held:
                got.append(held)

        with apec_lock.heavy_lock(5, "first"):
            thread = threading.Thread(target=second)
            thread.start()
            time.sleep(0.5)
            self.assertEqual(got, [])  # still waiting
        thread.join(5)
        self.assertEqual(got, [True])

    def test_holder_shows_the_label_only_while_held_and_lock_released_on_raise(self) -> None:
        self.assertEqual(apec_lock.holder(), "")
        with apec_lock.heavy_lock(1, "apec release abc"):
            self.assertIn("apec release abc", apec_lock.holder())
        self.assertEqual(apec_lock.holder(), "")

        # released when the body raises
        with self.assertRaises(RuntimeError), apec_lock.heavy_lock(1, "boom"):
            raise RuntimeError
        with apec_lock.heavy_lock(0, "after") as held:
            self.assertTrue(held)

    def test_stale_label_without_a_held_lock_reads_as_empty(self) -> None:
        apec_lock.lock_path().write_text("apec worker heavy X (pid 999999)\n", encoding="utf-8")
        self.assertEqual(apec_lock.holder(), "")
        with apec_lock.heavy_lock(1, "live"):
            self.assertIn("live", apec_lock.holder())


if __name__ == "__main__":
    unittest.main()
