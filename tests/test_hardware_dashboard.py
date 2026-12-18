import unittest

from dashboard_tui.metrics import dashboard_rows, gauge, metric_row


def sample(metric, value, **labels):
    return {"metric": {"tui_metric": metric, **labels}, "value": [0, str(value)]}


class HardwareDashboardTests(unittest.TestCase):
    def test_gpu_fields_are_combined_per_device_and_node(self):
        rows = dashboard_rows([
            sample("gpu", 0.25, node="nvidia-host", device="0", name="RTX"),
            sample("used", 2 * 1024**3, node="musa-host", device="0", name="MT"),
            sample("total", 8 * 1024**3, node="musa-host", device="0", name="MT"),
            sample("temp", "NaN", node="musa-host", device="0", name="MT"),
        ])
        text = "\n".join(row for _, row in rows)
        self.assertIn("NODE  musa-host", text)
        self.assertIn("GPU 0 · MT · -- C", text)
        self.assertIn("25.0%  2.00 / 8.00 GiB", text)
        self.assertIn("GPU 0 · RTX", text)

    def test_exporter_failure_is_distinct_from_target_down(self):
        rows = dashboard_rows([
            sample("up", 1, job="musa", instance="host:9500"),
            sample("collect", 0, job="musa", instance="host:9500"),
            sample("up", 0, job="node", instance="host:9100"),
        ])
        self.assertTrue(any(style == "error" and "COLLECT FAILED" in text for style, text in rows))
        self.assertTrue(any(style == "error" and "DOWN" in text for style, text in rows))

    def test_metric_threshold_styles(self):
        for value, role in ((None, "muted"), (0.69, "ok"), (0.7, "warning"), (0.9, "critical")):
            with self.subTest(value=value):
                self.assertEqual(metric_row("CPU", value)[0], role)

    def test_gauge_missing_and_out_of_range(self):
        self.assertEqual(gauge(None, 4), "[----]     --")
        self.assertTrue(gauge(1.25, 4).startswith("[####]"))
