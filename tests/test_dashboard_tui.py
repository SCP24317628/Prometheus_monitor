"""Offline checks for the query, chart and keyboard paths of dashboard_tui."""
import io
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import patch

from dashboard_tui.app import Dashboard
from dashboard_tui.demo import demo_samples
from dashboard_tui.view import VIEWS, panels, plot
from dashboard_tui.metrics import WINDOWS, History, fetch_samples, group_samples, series_key

KEYS = SimpleNamespace(KEY_RIGHT=101, KEY_LEFT=102, KEY_UP=103, KEY_DOWN=104,
                       KEY_NPAGE=105, KEY_PPAGE=106, KEY_HOME=107)


def lines(rows):
    return ["".join(s for _, s in row) for row in rows]


class QueryTests(unittest.TestCase):
    def test_package_and_directory_entry_points(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        for command in (["-m", "dashboard_tui"], ["dashboard_tui/"]):
            with self.subTest(command=command):
                result = subprocess.run([sys.executable, *command, "--help"], cwd=root,
                                        capture_output=True, text=True, check=True)
                self.assertIn("--demo", result.stdout)
                self.assertIn("--config", result.stdout)

    def test_prometheus_source_only_needs_platform_address(self):
        with tempfile.TemporaryDirectory() as folder:
            config = pathlib.Path(folder) / "monitoring.yml"
            for port in (None, 19090):
                with self.subTest(port=port):
                    settings = {"public_host": "127.0.0.1"}
                    if port:
                        settings["prometheus_port"] = port
                    config.write_text(json.dumps({"platform": settings}), encoding="utf-8")
                    ui = Dashboard(SimpleNamespace(config=config, demo=False, window="5m", view="hardware"))
                    self.assertEqual(ui.source, f"http://127.0.0.1:{port or 9090}/")

    @patch("dashboard_tui.metrics.urllib.request.urlopen")
    def test_range_only_fetches_plotted_metrics_and_limits_points(self, urlopen):
        for window in (None, *WINDOWS.values()):
            with self.subTest(window=window):
                payload = {"status": "success", "data": {"resultType": "matrix" if window else "vector",
                                                         "result": demo_samples(25000, window)}}
                urlopen.return_value = io.BytesIO(json.dumps(payload).encode())
                self.assertEqual(fetch_samples("http://localhost:9090/", 25000, window),
                                 payload["data"]["result"])
                args, kwargs = urlopen.call_args
                params = urllib.parse.parse_qs(kwargs["data"].decode())
                query = params["query"][0]
                self.assertIn("by (node, role)", query)
                self.assertIn("sglang:inter_token_latency_seconds_sum", query)
                self.assertIn("sglang:time_to_first_token_seconds_count", query)
                self.assertIn('rate(node_network_receive_bytes_total{device!~"lo|veth.*|docker.*"}[1m])', query)
                self.assertIn("rate(node_network_transmit_bytes_total", query)
                self.assertIn("by (node, instance, device, port)", query)
                for direction in ("received", "transmitted"):
                    self.assertIn(f"rate(node_infiniband_port_data_{direction}_bytes_total[1m])", query)
                if window:
                    self.assertTrue(args[0].endswith("/api/v1/query_range"))
                    self.assertEqual(int(params["start"][0]), 25000 - window)
                    self.assertEqual(int(params["end"][0]), 25000)
                    self.assertLessEqual(window / int(params["step"][0]), 180)
                    self.assertNotIn("temperature_celsius", query)
                else:
                    self.assertTrue(args[0].endswith("/api/v1/query"))
                    self.assertEqual(params["time"], ["25000"])
                    self.assertIn("temperature_celsius", query)

    def test_node_gpu_and_role_are_independent_and_history_expires(self):
        history = History()
        samples = [
            {"metric": {"node": node, "tui_metric": metric, **labels},
             "values": [[29990, "NaN"], [29995, "0.5"], [30000, str(i)]]}
            for i, (node, metric, labels) in enumerate([
                ("a", "gpu", {"device": "0"}), ("b", "gpu", {"device": "0"}),
                ("a", "gpu", {"device": "1"}), ("a", "running", {"role": "prefill"}),
                ("a", "running", {"role": "decode"}),
            ])
        ]
        history.update(samples, 30000)
        history.update(list(reversed(samples)), 30000)
        for i, sample in enumerate(samples):
            key = series_key(sample["metric"])
            self.assertEqual(history.window(key, 30000, 300), [(29995, .5), (30000, i)])
        history.update([], 51601)
        self.assertFalse(history.points)

    def test_outage_shows_history_without_inventing_current_samples(self):
        h = History()
        h.update(demo_samples(25000), 25000)
        nodes = group_samples([{"metric": {"node": "decode-01", "tui_metric": "up"}, "value": [26000, "0"]}])
        self.assertFalse(h.visible_nodes(nodes, 26000, 300)["decode-01"].devices)
        visible = h.visible_nodes(nodes, 26000, 3600)
        self.assertFalse(nodes["decode-01"].devices)
        text = "\n".join(lines(panels(visible, h, 26000, "1h", "Hardware", 80)))
        self.assertIn("DOWN", text)
        self.assertIn("GPU 1", text)
        self.assertIn("VRAM --", text)
        self.assertRegex(text, "[\u2801-\u28ff]")

    def test_layout_and_missing_tpot(self):
        h = History()
        live = demo_samples(26000)
        h.update(demo_samples(26000, 300), 26000)
        nodes = group_samples(live)
        for view in VIEWS[:-1]:
            for width in (36, 79, 110, 145):
                rows = lines(panels(nodes, h, 26000, "5m", view, width))
                self.assertTrue(all(len(s) <= width for s in rows if s.startswith(("│", "╭", "╰"))))
                self.assertRegex("".join(rows), "[\u2801-\u28ff]")
        text = "\n".join(lines(panels({"prefill-02": nodes["prefill-02"]}, h, 26000, "5m", "SGLang", 80)))
        self.assertRegex(text, r"TPOT / ITL · mean +-- ms")
        self.assertNotIn("decode", text)

    def test_plot_respects_gaps_and_zero_values(self):
        chart = plot([(100, 0), (200, 1)], 100, 200, 12, 4, 1, 8)
        self.assertTrue(chart[0][-1].strip())
        self.assertTrue(chart[-1][0].strip())
        self.assertFalse(any(row[1:-1].strip() for row in chart))

    def test_network_ports_preserve_direction_and_history_during_outage(self):
        h = History()
        samples = [
            {"metric": {"node": "a", "device": "mlx5", "port": port, "tui_metric": metric},
             "value": [30000, str(value)]}
            for port, metric, value in [("1", "rdma_rx", 0), ("2", "rdma_rx", 2e9),
                                        ("2", "rdma_tx", 1250000)]
        ]
        h.update(samples, 30000)
        nodes = group_samples(samples)
        self.assertEqual(len(nodes["a"].interfaces), 2)
        text = "\n".join(lines(panels(nodes, h, 30000, "5m", "Network", 80)))
        for label in ("port 1", "port 2", "0.00 B/s", "2.00 GB/s", "1.25 MB/s", "-- B/s"):
            self.assertIn(label, text)
        offline = h.visible_nodes({}, 30005, 300)
        text = "\n".join(lines(panels(offline, h, 30005, "5m", "Network", 80)))
        self.assertEqual(text.count("-- B/s"), 4)
        self.assertRegex(text, "[\u2801-\u28ff]")
        self.assertFalse(h.visible_nodes({}, 30301, 300))


class InteractionTests(unittest.TestCase):
    def setUp(self):
        self.ui = Dashboard(SimpleNamespace(demo=True, config=None, window="5m", view="hardware"))
        self.ui.poll(self)
        self.ui.poll(self)
        self.ui.frame(80, 21)

    def submit(self, func, *args):
        future = Future()
        future.set_result(func(*args))
        return future

    def test_startup_placeholders_are_replaced_without_recording_fake_samples(self):
        ui = Dashboard(SimpleNamespace(demo=True, config=None, window="5m", view="hardware"))
        ui.poll(self)
        initial = "\n".join(lines(ui.frame(79, 21)[1]))
        for label in ("CPU", "Memory", "GPU --", "VRAM --", "Network", "RX --", "TX --"):
            self.assertIn(label, initial)
        self.assertNotIn("Waiting for data", initial)
        self.assertNotIn("0.0%", initial)
        self.assertFalse(ui.nodes)
        self.assertFalse(ui.history.points)
        ui.poll(self)
        live = "\n".join(lines(ui.frame(79, 21)[1]))
        self.assertIn("GPU 0", live)
        self.assertIn("GB/s", live)
        self.assertNotIn("RX --", live)

    def test_first_local_sample_keeps_network_panels_until_rates_are_ready(self):
        ui = Dashboard(SimpleNamespace(demo=False, config=None, window="5m", view="hardware"))
        ui.fetch = lambda: [{"metric": {"node": "host", "tui_metric": "ram"}, "value": [0, 0.25]}]
        ui.poll(self)
        ui.poll(self)
        first = "\n".join(lines(ui.frame(79, 40)[1]))
        self.assertIn("25.0%", first)
        self.assertRegex(first, r"CPU +--")
        self.assertIn("RX · Receive", first)
        self.assertIn("TX · Transmit", first)
        self.assertEqual(first.count("-- B/s"), 2)

    def test_keyboard_and_backfill(self):
        ui = self.ui
        ui.key(KEYS.KEY_RIGHT, KEYS, 21)
        self.assertEqual(ui.selected, "decode-01")
        ui.key(KEYS.KEY_NPAGE, KEYS, 10)
        self.assertEqual(ui.offset, 10)
        ui.key(ord("\t"), KEYS, 10)
        self.assertEqual((ui.offset, ui.view), (0, "SGLang"))
        ui.key(ord("4"), KEYS, 10)
        ui.poll(self)
        ui.poll(self)
        self.assertEqual(ui.loaded, "6h")
        self.assertGreater(len(ui.history.window(("decode-01", "", "cpu"), ui.end, 21600)), 170)
        ui.key(KEYS.KEY_LEFT, KEYS, 21)
        self.assertIsNone(ui.selected)

    def test_hardware_shows_live_network_and_all_interface_charts_by_default(self):
        ui = self.ui
        first_page = "\n".join(lines(ui.frame(79, 21)[1]))
        for text in ("CPU", "Memory", "GPU 0", "Network", "RX ", "TX "):
            self.assertIn(text, first_page)
        hardware = "\n".join(lines(ui.frame(79, 200)[1]))
        self.assertLess(hardware.index("GPU 1"), hardware.index("RX · Receive"))
        self.assertLess(hardware.index("RX · Receive"), hardware.index("prefill-02"))
        for name, node in ui.nodes.items():
            network = panels({name: node}, ui.history, ui.end, ui.window, "Network", 79)
            self.assertIn("\n".join(lines(network)), hardware)

    def test_network_filter_across_nodes_and_reset(self):
        ui = self.ui
        ui.key(ord("n"), KEYS, 21)
        self.assertEqual(ui.view, "Network")
        ui.key(ord("]"), KEYS, 21)
        text = "\n".join(lines(ui.frame(80, 21)[1]))
        self.assertIn("decode-01", text)
        self.assertIn("prefill-02", text)
        self.assertIn("RDMA", text)
        self.assertNotIn("Ethernet", text)
        ui.key(ord("]"), KEYS, 21)
        ui.key(KEYS.KEY_RIGHT, KEYS, 21)
        text = "\n".join(lines(ui.frame(80, 21)[1]))
        self.assertIn("Ethernet", text)
        self.assertNotIn("prefill-02", text)
        self.assertNotIn("RDMA", text)
        ui.key(ord("["), KEYS, 21)
        self.assertEqual(ui.interface, ("RDMA", "mlx5_0", "1"))
        ui.key(ord("n"), KEYS, 21)
        self.assertIsNone(ui.interface)

    def test_request_failure_retains_snapshot_and_recovers(self):
        ui = self.ui
        previous = ui.current
        ui.pending = Future()
        ui.pending.set_exception(TimeoutError("timeout"))
        ui.poll(self)
        self.assertIn("STALE", ui.status[1])
        self.assertIs(previous, ui.current)
        ui.key(ord("r"), KEYS, 21)
        ui.poll(self)
        ui.poll(self)
        self.assertNotIn("STALE", ui.status[1])
        self.assertTrue(ui.current)

    def test_late_history_cannot_mark_another_window_loaded(self):
        ui = self.ui
        ui.key(ord("3"), KEYS, 21)
        ui.poll(self)
        ui.key(ord("2"), KEYS, 21)
        ui.poll(self)
        self.assertEqual(ui.loaded, "5m")
        ui.poll(self)
        self.assertEqual(ui.loaded, "15m")


if __name__ == "__main__":
    unittest.main()
