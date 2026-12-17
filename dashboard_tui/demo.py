"""Deterministic sample data for previewing the TUI without a server."""
from math import sin

from .metrics import CHARTS, step_for


def demo_samples(end: int, window: int | None = None) -> list[dict]:
    result = []
    for index, role in enumerate(("decode", "prefill")):
        node = f"{role}-0{index + 1}"

        def add(metric, base, swing=0, phase=0, **labels):
            if window and metric not in CHARTS:
                return

            def point(t):
                wave = 0.6 * sin(t / 62 + phase) + 0.3 * sin(t / 19 + phase) + 0.1 * sin(t / 5)
                v = base + swing * wave
                return [t, round(v) if metric in ("running", "queue") else v]

            row = {"metric": {"node": node, "tui_metric": metric, **labels}}
            if window:
                row["values"] = [point(t) for t in range(end - window, end + 1, step_for(window))]
            else:
                row["value"] = point(end)
            result.append(row)

        add("cpu", 0.46, 0.38, index)
        add("ram", 0.72, 0.09, index + 3)
        add("rx", 75e6, 54e6, index, device="eth0")
        add("tx", 12e6, 10e6, index + 1, device="eth0")
        add("rdma_rx", 9e9, 6e9, index + 2, device="mlx5_0", port="1")
        add("rdma_tx", 5e9, 4e9, index + 3, device="mlx5_0", port="1")
        for device in range(2):
            labels = {"device": str(device), "name": ("NVIDIA H100", "MUSA MTT")[index]}
            add("gpu", 0.75, 0.23, device + index, **labels)
            add("used", (52 + device * 9) * 2**30, **labels)
            add("total", 80 * 2**30, **labels)
            add("temp", 61 + device * 7, **labels)
            add("power", 312 + device * 34, **labels)
        add("running", 36, 27, role=role)
        add("queue", 6, 6, 1, role=role)
        if role == "decode":
            add("throughput", 1460, 720, 1, role=role)
            add("ttft", 135, 87, 2, role=role)
            add("tpot", 18, 6, 3, role=role)
            add("e2e", 2810, 1440, 4, role=role)
        for job, port in (("node", 9100), ("musa" if index else "nvidia_smi", 9500 if index else 9501),
                          ("sglang", 30000)):
            add("up", 1, job=job, instance=f"{node}:{port}")
    return result
