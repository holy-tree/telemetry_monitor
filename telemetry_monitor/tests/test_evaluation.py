import unittest

from telemetry_monitor.evaluation import export_evaluation


class EvaluationTruthTest(unittest.TestCase):
    def test_effective_fragments_keep_identity_and_exclude_masked_samples(self):
        base = 1764157800
        planned = dict(id="f1", kind="offset", source="manual", channels=["x"],
                       start_s=base, end_s=base + 4, amplitude=0.02)
        samples = [dict(sensor="gyroscope", run_id="run", seq=seq, t_s=base + seq,
                        faults=[dict(planned, effective=effective)])
                   for seq, effective in enumerate((True, False, True, True))]
        header, truth, injections = export_evaluation(samples, 1)
        self.assertEqual(header["window"], dict(start_s=base, end_s=base + 4))
        self.assertIn(dict(id="gyroscope_x", unit="rad/s"), header["channels"])
        self.assertEqual(truth, [dict(event_id="f1", channel="gyroscope_x", category="Anomaly",
                                      start_s=base + a, end_s=base + b) for a, b in ((0, 1), (2, 4))])
        self.assertEqual(len(injections), 1)
        self.assertEqual(injections[0]["end_s"], base + 4)

    def test_ineffective_fault_retained_only_in_injection_log(self):
        sample = dict(sensor="sun_sensor", run_id="run", seq=0, t_s=1764157800,
                      faults=[dict(id="f1", kind="stuck_zero", source="manual", channels=["cell_0"],
                                   start_s=1764157800, end_s=1764157803, amplitude=None, effective=False)])
        _, truth, injections = export_evaluation([sample], 5)
        self.assertEqual(truth, [])
        self.assertEqual(injections[0]["channels"], ["sun_sensor_cell_0"])
