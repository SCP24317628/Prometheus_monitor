"""Terminal-independent panel layout and time-based Braille line drawing."""
from __future__ import annotations

from itertools import groupby
from unicodedata import east_asian_width

from .metrics import (
    INFERENCE, NETWORK_COUNTERS, REFRESH, WINDOWS, History, Node, compact_rows, gpu_info,
    severity, step_for,
)

VIEWS = ("Hardware", "SGLang", "Network", "Summary")
VIEW_NAMES = {view.lower(): view for view in VIEWS}
LABELS = {
    "cpu": ("CPU", "%"), "ram": ("Memory", "%"), "gpu": ("GPU", "%"),
    "running": ("Running", ""), "queue": ("Queued", ""),
    "throughput": ("Generation", " tok/s"), "ttft": ("TTFT · mean", " ms"),
    "tpot": ("TPOT / ITL · mean", " ms"), "e2e": ("E2E · mean", " ms"),
    **{key: ("RX · Receive" if key.endswith("rx") else "TX · Transmit", " B/s")
       for key in NETWORK_COUNTERS},
}
Span = tuple[str, str]
Row = list[Span]


def fit(text: str, width: int) -> str:
    """Keep user-supplied labels within the panel, including wide characters."""
    chars = []
    for char in text:
        cells = 2 if east_asian_width(char) in ("W", "F") else 1
        if cells > width:
            break
        chars.append(char if char.isprintable() else " ")
        width -= cells
    return "".join(chars) + " " * width


def plot(points, start, end, width, height, maximum, max_gap) -> list[str]:
    """Use two by four dots per cell. Don't connect across missing samples."""
    dots = ((1, 2, 4, 64), (8, 16, 32, 128))
    grid = [[0] * width for _ in range(height)]
    previous = None
    def column(point):
        return round((point[0] - start) / (end - start) * (width * 2 - 1))

    # Average dense samples in each dot column instead of painting a solid band.
    for x, bucket in groupby(points, column):
        samples = list(bucket)
        value = sum(v for _, v in samples) / len(samples)
        y = round((1 - max(0, min(value / maximum, 1))) * (height * 4 - 1))
        x0, y0 = (x, y) if previous is None or samples[0][0] - previous[0] > max_gap else previous[1:]
        steps = max(abs(x - x0), abs(y - y0), 1)
        for i in range(steps + 1):
            col = round(x0 + (x - x0) * i / steps)
            row = round(y0 + (y - y0) * i / steps)
            grid[row // 4][col // 2] |= dots[col % 2][row % 4]
        previous = samples[-1][0], x, y
    return ["".join(chr(0x2800 + bits) if bits else " " for bits in row) for row in grid]


def number(value):
    return f"{value:,.1f}" if value >= 10 else f"{value:.2f}"


def byte_rate(value: float, compact=False) -> str:
    for prefix in ("", "k", "M", "G", "T"):
        if value < 1000 or prefix == "T":
            break
        value /= 1000
    if compact:
        return f"{value:.3g}{prefix}B/s"
    return f"{value:.2f} {prefix}B/s"


def network_interfaces(nodes):
    interfaces = {interface for node in nodes for interface in node.interfaces}
    return sorted(interfaces, key=lambda key: (key[0] != "RDMA", key))


def card(title, metric, value, points, end, window, width, details, step) -> list[Row]:
    seconds = WINDOWS[window]
    unit = LABELS[metric][1]
    ratio = unit == "%"
    if value is None:
        current = "--" + unit if not ratio else "--"
    elif metric in NETWORK_COUNTERS:
        current = byte_rate(value)
    elif ratio:
        current = f"{value:.1%}"
    elif metric in ("running", "queue"):
        current = f"{value:,.0f}"
    else:
        current = number(value) + unit
    color = "accent" if metric in ("ttft", "tpot", "e2e", "tx", "rdma_tx") else "panel"
    if ratio:
        color = severity(value)
    w = width - 4
    border = ("border", "│ ")
    right = ("border", " │")
    rows = [[("border", "╭" + "─" * (width - 2) + "╮")],
            [border, ("title", fit(title, w - len(current) - 1)), (color, " " + current), right]]
    if points:
        peak = max(v for _, v in points)
        maximum = 1 if ratio or peak <= 0 else peak
        top = "100%" if ratio else f"{maximum:.1f}".removesuffix(".0")
        if len(top) > 8 or top == "0":
            top = f"{maximum:.2g}"
        if metric in NETWORK_COUNTERS:
            top = byte_rate(maximum, compact=True)
        axis = min(12, max(4, len(top)))
        chart = plot(points, end - seconds, end, w - axis - 2, 4, maximum, step * 1.6)
        for label, line in zip((top, "", "", "0"), chart):
            rows.append([border, ("muted", fit(label, axis) + " │"), (color, line), right])
    else:
        for line in ("", "No samples" if end else "--", "", ""):
            rows.append([border, ("muted", line.center(w)), right])
    for style, text in details:
        rows.append([border, (style, fit(text, w)), right])
    rows.append([("border", "╰─ -" + window + " " + "─" * (width - len(window) - 12) + " now ─╯")])
    return rows


def grid(items, columns: int, width: int, history: History, end: int, window: str):
    for i in range(0, len(items), columns):
        batch = items[i:i + columns]
        cell = width // len(batch)
        cards = []
        for title, key, value, details in batch:
            points = history.window(key, end, WINDOWS[window])
            step = REFRESH if history.local else step_for(WINDOWS[window])
            cards.append(card(title, key[2], value, points, end, window, cell, details, step))
        for line in zip(*cards):
            yield [span for part in line for span in part]


def network_rows(name, node, columns, width, history, end, window, selected_interface=None):
    if not node.interfaces and (not end or history.local):
        yield [("header", f"  {name}  /  Network" if end else "  Network")]
        items = [(LABELS[m][0], (name, "", m), None, ()) for m in ("rx", "tx")]
        yield from grid(items, columns, width, history, end, window)
        return
    for interface in network_interfaces([node]):
        if selected_interface and selected_interface != interface:
            continue
        kind, device, port = interface
        values = node.interfaces[interface]
        label = f"{device} · port {port}" if port else device
        yield [("header", f"  {name}  /  {kind}  /  {label}")]
        metrics = ("rdma_rx", "rdma_tx") if kind == "RDMA" else ("rx", "tx")
        items = [(LABELS[m][0], (name, interface, m), values.get(m), ()) for m in metrics]
        yield from grid(items, columns, width, history, end, window)


def network_overview(node: Node, local: bool) -> Row:
    """Keep one live interface visible even when GPU panels extend below the fold."""
    live = {key: rates for key, rates in node.interfaces.items() if rates}
    if not live:
        hint = "Needs two samples" if local else "No current samples"
        return [("muted", f"  Network  ·  RX --  TX --  ·  {hint}")]
    (kind, device, port), values = max(live.items(), key=lambda item: sum(item[1].values()))
    label = f"{device}:{port}" if port else device
    row = [("header", f"  Network  ·  Top {kind} {label}")]
    for direction, style in (("rx", "panel"), ("tx", "accent")):
        metric = f"rdma_{direction}" if kind == "RDMA" else direction
        rate = byte_rate(values[metric]) if metric in values else "--"
        row.append((style, f"  {direction.upper()} {rate}"))
    return row


def panels(nodes: dict[str, Node], history: History, end: int, window: str,
           view: str, width: int, selected_interface=None) -> list[Row]:
    if width < 36:
        return [[("warning", "Widen terminal to 37 columns")]]
    # Use a display-only shell until the first response identifies the actual nodes.
    if not end:
        nodes = {"--": Node(system={"cpu": None, "ram": None}, roles={"--": {}})}
    if view == "Summary":
        return [[row] for row in compact_rows(nodes)]
    rows = []
    columns = min(3, width // 36)
    for name, node in sorted(nodes.items()):
        if view == "Network":
            rows.extend(network_rows(name, node, columns, width, history, end, window, selected_interface))
            continue
        if view == "SGLang":
            for role, values in sorted(node.roles.items()):
                rows.append([("header", f"  {name}  /  {role}  ·  SGLang")])
                items = [(LABELS[m][0], (name, role, m), values.get(m), ()) for m in INFERENCE]
                rows.extend(grid(items, columns, width, history, end, window))
            continue

        targets = list(node.target_rows())
        failed = sum(style == "error" for style, _ in targets)
        if end:
            state = f"{len(targets) - failed}/{len(targets)} UP" if targets else "No targets"
            rows.append([("header", f"  {name}  /  {len(node.devices)} GPU  ·  "),
                         ("error" if failed else "ok", state)])
        else:
            rows.append([("header", "  Node --  /  GPU --  ·  Targets --")])
        rows.append(network_overview(node, history.local))
        if node.system or history.local:
            items = [(LABELS[m][0], (name, "", m), node.system.get(m), ()) for m in ("cpu", "ram")]
            rows.extend(grid(items, columns, width, history, end, window))
        devices = []
        if not end or (history.local and not node.devices and not node.system):
            details = [("muted", "-- C · -- W"), ("muted", "VRAM --  -- / -- GiB")]
            devices.append(("GPU --", (name, "", "gpu"), None, details))
        for device, gpu in sorted(node.devices.items()):
            ratio, memory, thermal = gpu_info(gpu)
            vram = f"{ratio:.0%}" if ratio is not None else "--"
            details = [("normal", thermal), (severity(ratio), f"VRAM {vram}  {memory}")]
            devices.append((f"GPU {device[0]} · {device[2]}", (name, device, "gpu"), gpu.get("gpu"), details))
        rows.extend(grid(devices, columns, width, history, end, window))
        rows.extend(network_rows(name, node, columns, width, history, end, window))
        rows.extend([row] for row in targets)
    if view == "Network" and not rows:
        hint = ("Local rates need two successful node_exporter samples." if history.local
                else "Check node_exporter targets or select a longer time range.")
        return [[("muted", "  No network samples.")], [("muted", "  " + hint)]]
    return rows or [[("muted", "  No SGLang samples. Check the selected node and Prometheus targets."
                      if view == "SGLang" else "  No samples returned.")]]
