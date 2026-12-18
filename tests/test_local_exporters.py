import unittest
from unittest.mock import patch

from dashboard_tui.local_exporters import LocalExporters


class LocalExporterTests(unittest.TestCase):
    def test_network_rates_use_elapsed_time_and_skip_resets_and_gaps(self):
        def response(port):
            if port == 9100 and count is not None:
                return (f'node_network_receive_bytes_total{{device="eth0"}} {count}\n'
                        f'node_network_transmit_bytes_total{{device="eth0"}} {count * 2}\n'
                        f'node_infiniband_port_data_received_bytes_total{{device="mlx5",port="1"}} {count * 3}\n'
                        f'node_infiniband_port_data_received_bytes_total{{device="mlx5",port="2"}} {count * 4}\n'
                        f'node_infiniband_port_data_transmitted_bytes_total{{device="mlx5",port="1"}} {count * 5}\n'
                        f'node_network_receive_bytes_total{{device="lo"}} {count}\n'
                        f'node_network_transmit_bytes_total{{device="docker0"}} {count}\n'
                        f'node_network_receive_bytes_total{{device="veth123"}} {count}\n')

        fetch = LocalExporters()
        readings = []
        with patch("dashboard_tui.local_exporters.scrape", side_effect=response), \
                patch("dashboard_tui.local_exporters.monotonic", side_effect=[1, 3.5, 4, 5, 6, 7, 8]):
            for count in (100, 125, 5, 5, None, 200, 300):
                readings.append({(s["metric"]["tui_metric"], s["metric"]["device"], s["metric"]["port"]):
                                 s["value"][1] for s in fetch() if "device" in s["metric"]})
        self.assertEqual(readings[1], {("rx", "eth0", ""): 10, ("tx", "eth0", ""): 20,
                                      ("rdma_rx", "mlx5", "1"): 30, ("rdma_rx", "mlx5", "2"): 40,
                                      ("rdma_tx", "mlx5", "1"): 50})
        for i in (0, 2, 4, 5):
            self.assertFalse(readings[i])
        self.assertEqual(readings[3]["rx", "eth0", ""], 0)
        self.assertEqual(readings[6]["rx", "eth0", ""], 100)

    def test_direct_scrape_and_cpu_delta(self):
        def response(port):
            if port == 9100:
                return (f'node_cpu_seconds_total{{cpu="0",mode="idle"}} {idle}\n'
                        f'node_cpu_seconds_total{{cpu="0",mode="user"}} {user}\n'
                        'node_memory_MemAvailable_bytes 25\nnode_memory_MemTotal_bytes 100\n')
            if port == 9501:
                return 'nvidia_gpu_utilization_ratio{device="0",name="RTX, Test"} 0.5\n'
            return None

        idle, user = 100, 30
        fetch = LocalExporters()
        with patch('dashboard_tui.local_exporters.scrape', side_effect=response):
            first = fetch()
            idle, user = 108, 32
            second = fetch()
        self.assertFalse(any(s['metric']['tui_metric'] == 'cpu' for s in first))
        values = {(s['metric']['job'], s['metric']['tui_metric']): s['value'][1] for s in second}
        self.assertAlmostEqual(values['node', 'cpu'], 0.2)
        self.assertEqual(values['node', 'ram'], 0.75)
        self.assertEqual(values['nvidia_smi', 'gpu'], 0.5)
        self.assertEqual(values['musa', 'up'], 0)
