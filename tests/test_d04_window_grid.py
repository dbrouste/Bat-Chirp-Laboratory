"""Edge cases for exact cached replay and D04 admissibility."""
import importlib.util
from pathlib import Path
import sys
import unittest

import numpy as np

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from d04_window_grid import anchor06, capture_profile, replay, write_profiles, read_profiles
from d04_window_grid_report import summaries


class ReplayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        dsp = os.environ.get("D04_GRID_DSP")
        if not dsp:
            raise unittest.SkipTest("Set D04_GRID_DSP to the exact DSP checkout")
        file = Path(dsp) / "bat_analysis/asymmetric_endpoints.py"
        spec = importlib.util.spec_from_file_location("grid_test_endpoints", file)
        cls.refiner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.refiner)

    def vector(self, ev, snr, anchor=2., minimum=3, duration=0.):
        times = np.arange(6, dtype=float)
        curve = np.column_stack([times, np.full(6, 0.5), np.ones(6)])
        return capture_profile(
            self.refiner.refine_asymmetric_endpoints, curve,
            times_s=times, freqs_hz=[0., 1.], evidence=np.tile(ev, (2, 1)),
            snr_db=np.tile(snr, (2, 1)), anchor_time_s=anchor, left_snr_db=10.,
            right_evidence_pct=50., min_points=minimum, min_duration_s=duration)

    def verify(self, profile, original, diag, expected, reason=None):
        cached, replay_diag = replay(self.refiner, profile, 10., 50.)
        np.testing.assert_array_equal(cached, original)
        self.assertEqual(diag, replay_diag)
        self.assertEqual(reason, diag["stop_reason"])
        self.assertEqual(expected, None if cached is None else cached[:, 0].tolist())

    def test_inclusive_edges_and_no_rejoin(self):
        self.verify(*self.vector([40, 60, 50, 50, 1, 100], [2, 10, 10, 1, 1, 1]),
                    [1., 2., 3.])

    def test_frozen_max_can_reject_anchor(self):
        self.verify(*self.vector([1, 60, 40, 60, 1, 100], [10]*6), None,
                    "experimental_anchor_below_relative_evidence")

    def test_missing_and_zero_evidence(self):
        for ev in ([np.nan]*6, [0]*6):
            self.verify(*self.vector(ev, [12]*6), None, "experimental_evidence_max_unavailable")

    def test_anchor_outside(self):
        self.verify(*self.vector([50]*6, [10]*6, anchor=-1), None,
                    "experimental_anchor_outside_guarded_path")

    def test_minimum_points_and_duration(self):
        for settings in (dict(minimum=4), dict(duration=3.)):
            self.verify(*self.vector([0, 60, 60, 60, 0, 0], [0, 10, 10, 10, 0, 0], **settings),
                        None, "experimental_insufficient_retained_support")

    def test_roundtrip(self):
        import os
        import tempfile
        profile, *_ = self.vector([20, 30, 40, 50, 60, 70], [10]*6)
        with tempfile.TemporaryDirectory(dir=os.environ.get("D04_GRID_OUTPUT")) as folder:
            path = Path(folder) / "profiles.npz"
            write_profiles(path, {"candidate-0": profile, "candidate-1": None})
            restored = dict(read_profiles(path))
            self.assertEqual(list(restored), ["candidate-0"])
            for a, b in zip(profile, restored["candidate-0"]):
                np.testing.assert_array_equal(a, b)


class AggregateTest(unittest.TestCase):
    def test_common_matches_and_individual_regressions(self):
        baseline = np.array([[2, 2, 1, 80], [3, 3, 1, 80], [np.nan]*4])
        result = summaries(np.array([[3, 1, .8, 82], [np.nan]*4, [1, 1, 1, 90]]), baseline)
        self.assertEqual((result["common"], result["losses"], result["gains"]), (1, 1, 1))
        self.assertEqual(result["worse"], [1, 0, 1, 0])

    def test_anchor06_moves_late_gate_before_sixty_percent(self):
        t = np.arange(30) * 0.0001
        curve = np.column_stack((t, np.full(30, 70000), np.ones(30)))
        power = np.ones((3, 30))
        power[:, 17:21] = .001
        grids = dict(times_s=t, freqs_hz=np.array([69000, 70000, 71000]),
                     stft_power=power, snr_db=np.full_like(power, 20.))
        self.assertEqual(len(anchor06(curve, 0., grids)), 17)


if __name__ == "__main__":
    unittest.main()
