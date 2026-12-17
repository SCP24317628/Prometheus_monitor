"""Prometheus queries and the per-node model shared by the dashboard views."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
import json
import math
import urllib.parse
import urllib.request

WINDOWS = {"5m": 300, "15m": 900, "1h": 3600, "6h": 21600}
REFRESH = 5
NETWORK_COUNTERS = {
    "rx": "node_network_receive_bytes_total",
    "tx": "node_network_transmit_bytes_total",
    "rdma_rx": "node_infiniband_port_data_received_bytes_total",
    "rdma_tx": "node_infiniband_port_data_transmitted_bytes_total",
}
EXCLUDED_INTERFACES = "lo|veth.*|docker.*"


def network_rate(metric: str, counter: str) -> str:
    if metric.startswith("rdma_"):
        return f"sum by (node, instance, device, port) (rate({counter}[1m]))"
    return f'sum by (node, instance, device) (rate({counter}{{device!~"{EXCLUDED_INTERFACES}"}}[1m]))'


GPU_FIELDS = {
    "gpu": "utilization_ratio", "used": "memory_used_bytes", "total": "memory_total_bytes",
    "temp": "temperature_celsius", "power": "power_watts",
}


def mean_latency(metric: str) -> str:
    def rate(suffix):
        return f"sum by (node, role) (rate(sglang:{metric}_seconds_{suffix}[5m]))"

    return f'1000 * {rate("sum")} / {rate("count")}'


INFERENCE = {
    "running": 'max by (node, role) (sglang:num_running_reqs{role="prefill"}) or '
               'sum by (node, role) (sglang:num_running_reqs{role!="prefill"})',
    "queue": 'max by (node, role) (sglang:num_queue_reqs{role="prefill"}) or '
             'sum by (node, role) (sglang:num_queue_reqs{role!="prefill"})',
    "throughput": 'sum by (node, role) (sum by (node, role, instance) (sglang:gen_throughput) '
                  'or sum by (node, role, instance) (rate(sglang:generation_tokens_total[1m])))',
    "ttft": mean_latency("time_to_first_token"),
    "tpot": mean_latency("inter_token_latency"),
    "e2e": mean_latency("e2e_request_latency"),
}
EXPRESSIONS = {
    "cpu": '1 - avg by (node, instance) (rate(node_cpu_seconds_total{mode="idle"}[1m]))',
    "ram": '1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes',
    "up": 'up{job!="prometheus"}',
    "collect": '{__name__=~"(musa_exporter|nvidia_smi_exporter|musa_dcgm)_scrape_success"}',
    **{key: ('{__name__=~"(musa|nvidia)_gpu_' + suffix + '"} '
             'or on (node, device) accelerator_gpu_' + suffix)
       for key, suffix in GPU_FIELDS.items()},
    **INFERENCE,
    **{key: network_rate(key, counter) for key, counter in NETWORK_COUNTERS.items()},
}
CHARTS = {"cpu", "ram", "gpu", *INFERENCE, *NETWORK_COUNTERS}


def query(history: bool) -> str:
    return " or ".join(
        f'label_replace(({expr}), "tui_metric", "{key}", "", "")'
        for key, expr in EXPRESSIONS.items() if not history or key in CHARTS
    )


def fetch_samples(base_url: str, end: int | None = None, window: int | None = None) -> list[dict]:
    """Request one vector or a bounded matrix of only the plotted series."""
    params = {"query": query(window is not None)}
    if window is not None:
        if end is None:
            raise ValueError("Range query needs an end time")
        params.update(start=end - window, end=end, step=step_for(window))
    elif end is not None:
        params.update(time=end)
    url = base_url.rstrip("/") + "/api/v1/" + ("query_range" if window else "query")
    body = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(url, data=body, timeout=5 if window else 2) as response:
        result = json.load(response)
    expected = "matrix" if window else "vector"
    if result.get("status") != "success" or result["data"]["resultType"] != expected:
        raise ValueError(result.get("error", "Unexpected Prometheus response"))
    return result["data"]["result"]


def step_for(window: int) -> int:
    return max(REFRESH, math.ceil(window / 180))


# A GPU's index alone is not unique across nodes or replaced devices.
Device = tuple[str, str, str]
Series = tuple[str, Device | str, str]


def series_key(labels: dict) -> Series:
    metric = labels["tui_metric"]
    node = labels.get("node") or labels.get("instance", "unknown")
    group = ""
    if metric in GPU_FIELDS:
        group = (labels.get("device", "?"), labels.get("uuid", labels.get("UUID", "")),
                 labels.get("name", labels.get("modelName", "GPU")))
    elif metric in INFERENCE:
        group = labels.get("role", "unknown")
    elif metric in NETWORK_COUNTERS:
        rdma = metric.startswith("rdma_")
        group = ("RDMA" if rdma else "Ethernet", labels.get("device", "?"),
                 labels.get("port", "?") if rdma else "")
    return node, group, metric


@dataclass
class Node:
    system: dict = field(default_factory=dict)
    devices: dict = field(default_factory=lambda: defaultdict(dict))
    roles: dict = field(default_factory=lambda: defaultdict(dict))
    interfaces: dict = field(default_factory=lambda: defaultdict(dict))
    targets: dict = field(default_factory=dict)
    collection: dict = field(default_factory=dict)

    def target_rows(self):
        for (job, instance), up in sorted(self.targets.items()):
            failed = self.collection.get((job, instance)) == 0
            state = "DOWN" if not up else "COLLECT FAILED" if failed else "UP"
            yield "ok" if state == "UP" else "error", f"  {state:14} {job} ({instance})"


def group_samples(samples: list[dict]) -> dict[str, Node]:
    nodes = defaultdict(Node)
    identities = {}
    for sample in samples:
        labels = sample["metric"]
        if labels.get("tui_metric") in GPU_FIELDS and labels.get("uuid"):
            identities[(labels.get("node") or labels.get("instance", "unknown"), labels.get("device", "?"))] = labels
    for sample in samples:
        labels = dict(sample["metric"])
        if labels.get("tui_metric") in GPU_FIELDS and not labels.get("uuid"):
            labels.update({k: v for k, v in identities.get((labels.get("node") or labels.get("instance", "unknown"), labels.get("device", "?")), {}).items() if k in ("uuid", "name", "modelName")})
        name, group, metric = series_key(labels)
        value = float(sample["value"][1])
        if not math.isfinite(value):
            continue
        node = nodes[name]
        if metric in ("cpu", "ram"):
            node.system[metric] = value
        elif metric in GPU_FIELDS:
            node.devices[group][metric] = value
        elif metric in INFERENCE:
            node.roles[group][metric] = value
        elif metric in NETWORK_COUNTERS:
            node.interfaces[group][metric] = value
        elif metric in ("up", "collect"):
            target = labels.get("job", "unknown"), labels.get("instance", "")
            (node.targets if metric == "up" else node.collection)[target] = value
    return dict(nodes)


class History:
    """Keep per-series timestamps so changing order, gaps and late backfills are safe."""

    def __init__(self, local=False):
        self.local = local
        self.points: dict[Series, dict[int, float]] = defaultdict(dict)

    def update(self, samples: list[dict], now: int):
        cutoff = now - max(WINDOWS.values())
        identities = {}
        for sample in samples:
            labels = sample["metric"]
            if labels.get("tui_metric") in GPU_FIELDS and labels.get("uuid"):
                identities[(labels.get("node") or labels.get("instance", "unknown"), labels.get("device", "?"))] = labels
        for sample in samples:
            labels = dict(sample["metric"])
            if labels.get("tui_metric") in GPU_FIELDS and not labels.get("uuid"):
                labels.update({k: v for k, v in identities.get((labels.get("node") or labels.get("instance", "unknown"), labels.get("device", "?")), {}).items() if k in ("uuid", "name", "modelName")})
            key = series_key(labels)
            if key[2] not in CHARTS:
                continue
            for stamp, raw in sample["values"] if "values" in sample else [sample["value"]]:
                value = float(raw)
                timestamp = int(stamp) or now  # Direct exporters have no query timestamp.
                if timestamp >= cutoff and math.isfinite(value):
                    self.points[key][timestamp] = value
        for key, points in list(self.points.items()):
            for stamp in list(points):
                if stamp < cutoff:
                    del points[stamp]
            if not points:
                del self.points[key]

    def window(self, key: Series, end: int, seconds: int):
        return sorted((t, v) for t, v in self.points.get(key, {}).items() if end - seconds <= t <= end)

    def visible_nodes(self, current: dict[str, Node], end: int, seconds: int) -> dict[str, Node]:
        """Preserve panels during outages without using past values as live readings."""
        visible = {name: replace(node, system=node.system.copy(), devices=dict(node.devices),
                                 roles=dict(node.roles), interfaces=dict(node.interfaces))
                   for name, node in current.items()}
        for (name, group, metric), points in self.points.items():
            if not any(end - seconds <= t <= end for t in reversed(points)):
                continue
            node = visible.setdefault(name, Node())
            if metric == "gpu":
                node.devices.setdefault(group, {})
            elif metric in INFERENCE:
                node.roles.setdefault(group, {})
            elif metric in NETWORK_COUNTERS:
                node.interfaces.setdefault(group, {})
            else:
                node.system.setdefault(metric, None)
        return visible


def gauge(value: float | None, width: int = 16) -> str:
    if value is None:
        return "[" + "-" * width + "]     --"
    filled = round(min(1, max(0, value)) * width)
    return f"[{'#' * filled}{'-' * (width - filled)}] {value:6.1%}"


def severity(value: float | None) -> str:
    return ("muted" if value is None else "critical" if value >= 0.9
            else "warning" if value >= 0.7 else "ok")


def metric_row(label: str, value: float | None, detail: str = "") -> tuple[str, str]:
    return severity(value), f"  {label:4} {gauge(value)}{detail}"


def gpu_info(gpu: dict):
    used, total = gpu.get("used"), gpu.get("total")
    ratio = used / total if used is not None and total is not None and total > 0 else None

    def memory(value):
        return f"{value / 1024**3:.2f}" if value is not None else "--"

    temp = f"{gpu['temp']:.0f} C" if "temp" in gpu else "-- C"
    power = f"{gpu['power']:.1f} W" if "power" in gpu else "-- W"
    return ratio, f"{memory(used)} / {memory(total)} GiB", f"{temp} · {power}"


def compact_rows(nodes: dict[str, Node]) -> list[tuple[str, str]]:
    rows = []
    for name, node in sorted(nodes.items()):
        rows.append(("header", f"  NODE  {name}  ·  Hardware overview"))
        if node.system:
            for key in ("cpu", "ram"):
                rows.append(metric_row(key.upper(), node.system.get(key)))
        for (index, _, model), gpu in sorted(node.devices.items()):
            ratio, memory, thermal = gpu_info(gpu)
            rows.extend([
                ("panel", f"  GPU {index} · {model} · {thermal}"),
                metric_row("GPU", gpu.get("gpu")),
                metric_row("VRAM", ratio, f"  {memory}"),
            ])
        rows.extend(node.target_rows())
        rows.append(("normal", ""))
    return rows or [("normal", "No metric samples returned by Prometheus.")]


def dashboard_rows(samples: list[dict]) -> list[tuple[str, str]]:
    return compact_rows(group_samples(samples))
