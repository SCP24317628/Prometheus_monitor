"""Scrape the dashboard's supported exporters directly on loopback."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import math
import re
import socket
from time import monotonic
import urllib.request
import http.client

from .metrics import EXCLUDED_INTERFACES, GPU_FIELDS, NETWORK_COUNTERS

TARGETS = {"node": 9100, "musa": 9500, "nvidia_smi": 9501}
NETWORK_METRICS = {name: key for key, name in NETWORK_COUNTERS.items()}
GPU_METRICS = {f"{vendor}_gpu_{suffix}": key for vendor in ("musa", "nvidia")
               for key, suffix in GPU_FIELDS.items()}
SAMPLE = re.compile(r'(\w+)(?:\{(.*)\})?\s+(\S+)(?:\s+-?\d+)?\s*')
LABEL = re.compile(r'(\w+)\s*=\s*("(?:[^"\\]|\\.)*")')


def parse_metrics(text: str):
    for line in text.splitlines():
        match = SAMPLE.fullmatch(line)
        if not match:
            continue
        name, labels, raw = match.groups()
        try:
            value = float(raw)
            if math.isfinite(value):
                yield name, {key: json.loads(val) for key, val in LABEL.findall(labels or "")}, value
        except ValueError:
            continue


def scrape(port: int) -> str | None:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/metrics", timeout=2) as response:
            return response.read().decode("utf-8")
    except (OSError, ValueError, http.client.HTTPException):
        return None


class LocalExporters:
    def __init__(self):
        self.node = socket.gethostname()
        self.cpu_times: dict[str, dict[str, float]] = {}
        self.network_bytes: dict[tuple[str, str, str], float] = {}
        self.network_time = None

    def __call__(self) -> list[dict]:
        with ThreadPoolExecutor(max_workers=len(TARGETS)) as pool:
            requests = {job: pool.submit(scrape, port) for job, port in TARGETS.items()}
            requests["node"].result()
            sampled_at = monotonic()  # GPU exporters may take longer than node_exporter.
        rows = []
        for job, port in TARGETS.items():
            text = requests[job].result()
            def add(metric, value, **labels):
                rows.append({"metric": {**labels, "tui_metric": metric, "node": self.node,
                                        "job": job, "instance": f"127.0.0.1:{port}"},
                             "value": [0, value]})

            add("up", int(text is not None))
            cpu: dict[str, dict[str, float]] = {}
            memory = {}
            counters = {}
            for name, labels, value in parse_metrics(text or ""):
                if name in GPU_METRICS:
                    add(GPU_METRICS[name], value, **{key: labels[key] for key in ("device", "uuid", "name") if key in labels})
                elif name in ("musa_exporter_scrape_success", "nvidia_smi_exporter_scrape_success", "musa_dcgm_scrape_success"):
                    add("collect", value)
                elif job == "node" and name == "node_cpu_seconds_total" and "cpu" in labels and "mode" in labels:
                    cpu.setdefault(labels["cpu"], {})[labels["mode"]] = value
                elif job == "node" and name in ("node_memory_MemAvailable_bytes", "node_memory_MemTotal_bytes"):
                    memory[name] = value
                elif job == "node" and name in NETWORK_METRICS and "device" in labels:
                    metric, device = NETWORK_METRICS[name], labels["device"]
                    rdma = metric.startswith("rdma_")
                    if not rdma and re.fullmatch(EXCLUDED_INTERFACES, device):
                        continue
                    port_id = labels.get("port", "?") if rdma else ""
                    counters[metric, device, port_id] = value
            if job == "node":
                elapsed = sampled_at - self.network_time if self.network_time is not None else 0
                for key, value in counters.items():
                    previous = self.network_bytes.get(key)
                    if previous is None or elapsed <= 0 or value < previous:
                        continue  # First sample or counter reset.
                    metric, device, port_id = key
                    add(metric, (value - previous) / elapsed, device=device, port=port_id)
                self.network_bytes, self.network_time = counters, sampled_at
                ratios = []
                for core, modes in cpu.items():
                    prev = self.cpu_times.get(core, {})
                    if "idle" in modes and modes.keys() == prev.keys():
                        deltas = {mode: value - prev[mode] for mode, value in modes.items()}
                        elapsed = sum(deltas.values())
                        if elapsed > 0 and min(deltas.values()) >= 0:
                            ratios.append(1 - deltas["idle"] / elapsed)
                self.cpu_times = cpu
                if ratios:
                    add("cpu", sum(ratios) / len(ratios))
                available = memory.get("node_memory_MemAvailable_bytes")
                total = memory.get("node_memory_MemTotal_bytes", 0)
                if available is not None and total > 0:
                    add("ram", 1 - available / total)
        return rows
