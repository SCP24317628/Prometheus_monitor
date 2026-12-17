"""Explore hardware, network traffic and SGLang metrics in an interactive terminal."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.client import HTTPException
import os
import pathlib
import sys
import time

from .view import VIEWS, VIEW_NAMES, fit, network_interfaces, panels
from .metrics import REFRESH, WINDOWS, History, fetch_samples, group_samples

FETCH_ERRORS = (OSError, HTTPException, ValueError, KeyError, TypeError, IndexError)


class Dashboard:
    def __init__(self, args):
        self.local = not args.config and not args.demo
        self.demo = args.demo
        if self.local:
            from .local_exporters import LocalExporters
            self.source = "Local exporters"
            self.fetch = LocalExporters()
        elif args.demo:
            from .demo import demo_samples
            self.source = "Synthetic data"
            self.fetch = demo_samples
        else:
            import yaml
            config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
            platform = config["platform"]
            host = platform["public_host"]
            port = int(platform.get("prometheus_port", 9090))
            self.source = f"http://{host}:{port}/"
            self.fetch = partial(fetch_samples, self.source)
        self.window = args.window
        self.view = VIEW_NAMES[args.view]
        self.selected = None
        self.interface = None
        self.offset = 0
        self.current = {}
        self.nodes = {}
        self.panel_key = None
        self.history = History(self.local)
        self.end = 0
        self.status = ("muted", "Connecting")
        self.pending = self.backfill = None
        self.refresh_at = self.retry_at = 0
        self.loaded = None
        self.history_error = ""

    def poll(self, workers):
        """Backfill independently so slow history never blocks current data or keys."""
        now = time.monotonic()
        changed = False
        if self.pending and self.pending.done():
            try:
                samples = self.pending.result()
                nodes = group_samples(samples)
                self.history.update(samples, self.request_time)
                self.current, self.end = nodes, self.request_time
                targets = [up for node in nodes.values() for up in node.targets.values()]
                if targets and not any(targets):
                    self.status = (("error", "OFFLINE · No local exporters reachable") if self.local
                                   else ("error", "ALL TARGETS DOWN"))
                elif not nodes:
                    self.status = ("warning", "EMPTY")
                else:
                    self.status = ("warning", "DEMO") if self.demo else ("ok", "LIVE")
            except FETCH_ERRORS as error:
                self.status = ("error", f"{'STALE' if self.end else 'OFFLINE'} · {error}")
            self.pending = None
            changed = True
        if self.backfill and self.backfill.done():
            if self.request_window == self.window:
                try:
                    self.history.update(self.backfill.result(), int(time.time()))
                    self.loaded = self.window
                    self.history_error = ""
                except FETCH_ERRORS as error:
                    self.history_error = f"History unavailable · {error}"
                    self.retry_at = now + 30
            self.backfill = None
            changed = True
        if self.pending is None and now >= self.refresh_at:
            self.request_time = int(time.time())
            self.pending = workers.submit(self.fetch) if self.local else workers.submit(self.fetch, self.request_time)
            self.refresh_at = now + REFRESH
        if not self.local and not self.backfill and self.loaded != self.window and now >= self.retry_at:
            self.request_window = self.window
            self.backfill = workers.submit(self.fetch, int(time.time()), WINDOWS[self.window])
            changed = True
        if changed:
            self.panel_key = None
        return changed

    def key(self, key, curses, page):
        if key in (curses.KEY_RIGHT, curses.KEY_LEFT):
            choices = [None, *sorted(self.nodes)]
            move = 1 if key == curses.KEY_RIGHT else -1
            self.selected = choices[(choices.index(self.selected) + move) % len(choices)]
            self.offset = 0
        elif self.view == "Network" and key in (ord("["), ord("]")):
            choices = [None, *network_interfaces(self.selected_nodes().values())]
            move = 1 if key == ord("]") else -1
            self.interface = choices[(choices.index(self.interface) + move) % len(choices)]
            self.offset = 0
        elif key in (ord("\t"), ord("n")):
            self.view = "Network" if key == ord("n") else VIEWS[(VIEWS.index(self.view) + 1) % len(VIEWS)]
            self.interface = None
            self.offset = 0
        elif ord("1") <= key <= ord("4"):
            self.window = list(WINDOWS)[key - ord("1")]
            self.retry_at = 0
            self.history_error = ""
        elif key == ord("r"):
            self.refresh_at = self.retry_at = 0
        elif key in (curses.KEY_UP, curses.KEY_DOWN, curses.KEY_NPAGE, curses.KEY_PPAGE):
            self.offset += {curses.KEY_UP: -1, curses.KEY_DOWN: 1, curses.KEY_NPAGE: page,
                            curses.KEY_PPAGE: -page}[key]
        elif key == curses.KEY_HOME:
            self.offset = 0

    def selected_nodes(self):
        return {self.selected: self.nodes[self.selected]} if self.selected else self.nodes

    def frame(self, width, page):
        self.nodes = self.history.visible_nodes(self.current, self.end, WINDOWS[self.window])
        if self.selected not in self.nodes:
            self.selected = None
        selected = self.selected_nodes()
        scope = self.selected or (f"All nodes ({len(selected)})" if self.end else "All nodes")
        if self.interface:
            if self.interface in network_interfaces(selected.values()):
                kind, device, port = self.interface
                scope += f"  /  {kind} {device}" + (f":{port}" if port else "")
            else:
                self.interface = None
        banner = [("banner", f" MONITOR  /  {self.view}  ·  {self.window}  ·  {scope}  /  {REFRESH}s ")]
        stamp = time.strftime("%H:%M:%S", time.localtime(self.end)) if self.end else "--:--:--"
        status = [self.status, ("muted", f"  {stamp}  {self.source}")]
        if self.history_error and self.end:
            status.insert(1, ("warning", "  " + self.history_error))
        elif self.backfill:
            status.insert(1, ("muted", "  Loading history…"))
        if self.local and self.view == "SGLang":
            rows = [[("muted", "  Use --config to query SGLang metrics from Prometheus.")]]
        else:
            # Scrolling a large cluster should not redraw every curve on every keypress.
            key = (self.window, self.view, self.selected, self.interface, width)
            if self.panel_key != key:
                self.panel_rows = panels(selected, self.history, self.end, self.window,
                                         self.view, width, self.interface)
                self.panel_key = key
            rows = self.panel_rows
        self.offset = max(0, min(self.offset, len(rows) - page))
        keys = " Tab view  n net  ←→ node  1-4 time  ↑↓/Pg scroll  r refresh  q quit"
        if self.view == "Network":
            keys = " Tab view  [] NIC  n all  ←→ node  1-4 time  ↑↓/Pg scroll  q quit"
        if width < len(keys):
            keys = (" Tab  [] NIC  n all  ←→ node  q quit" if self.view == "Network"
                    else " Tab view  1-4 time  ←→ node  q quit")
        progress = f" {self.offset + 1}-{min(len(rows), self.offset + page)}/{len(rows)} "
        footer = [("title", keys)]
        if width >= len(keys) + len(progress):
            footer.append(("muted", progress.rjust(width - len(keys))))
        return [banner, status], rows[self.offset:self.offset + page], footer


def palette(curses):
    styles = {"banner": curses.A_REVERSE, "title": curses.A_BOLD, "header": curses.A_BOLD,
              "error": curses.A_BOLD, "critical": curses.A_BOLD, "muted": curses.A_DIM}
    if not curses.has_colors():
        return styles
    try:
        curses.use_default_colors()
        bg = -1
    except curses.error:
        bg = curses.COLOR_BLACK
    colors = {"ok": curses.COLOR_GREEN, "error": curses.COLOR_RED, "warning": curses.COLOR_YELLOW,
              "panel": curses.COLOR_CYAN, "accent": curses.COLOR_MAGENTA}
    if curses.COLORS >= 256:
        colors.update(ok=78, error=203, warning=215, panel=81, accent=177, border=67, muted=245)
    for index, (role, fg) in enumerate(colors.items(), 1):
        if index >= curses.COLOR_PAIRS or fg >= curses.COLORS:
            break
        curses.init_pair(index, fg, bg)
        styles[role] = curses.color_pair(index)
    styles["critical"] = styles["error"]
    styles["header"] = styles.get("panel", 0) | curses.A_BOLD
    styles["banner"] = styles["header"] | curses.A_REVERSE
    return styles


def live_metrics(screen, curses, dashboard):
    styles = palette(curses)
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    screen.timeout(150)
    workers = ThreadPoolExecutor(max_workers=2)
    dirty = True
    try:
        while True:
            changed = dashboard.poll(workers)
            if changed or dirty:
                height, cols = screen.getmaxyx()
                page, width = max(0, height - 3), max(0, cols - 1)
                head, body, foot = dashboard.frame(width, page)
                screen.erase()
                lines = list(enumerate(head + body))[:height]
                if height >= 3:
                    lines.append((height - 1, foot))
                for y, spans in lines:
                    try:
                        if y == 0:
                            screen.hline(y, 0, " ", width, styles["banner"])
                        screen.move(y, 0)
                        for style, text in spans:
                            available = width - screen.getyx()[1]
                            if available <= 0:
                                break
                            if not text.isprintable() or len(text) >= available:
                                text = fit(text, available)
                            screen.addstr(text, styles.get(style, 0))
                    except curses.error:
                        pass  # Terminal resized while drawing.
                screen.refresh()
                dirty = False
            key = screen.getch()
            if key in (ord("q"), 27):
                return
            if key != -1:
                dashboard.key(key, curses, page)
                dirty = True
    finally:
        workers.shutdown(wait=False, cancel_futures=True)


def main() -> int:
    parser = argparse.ArgumentParser(prog="dashboard-tui", description=__doc__)
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--config", type=pathlib.Path, help="query Prometheus instead of local exporters")
    sources.add_argument("--demo", action="store_true", help="preview synthetic data without network access")
    parser.add_argument("--window", choices=WINDOWS, default="5m", help="initial time range (default: 5m)")
    parser.add_argument("--view", type=str.lower, choices=VIEW_NAMES,
                        default="hardware", help="initial view (default: hardware)")
    args = parser.parse_args()
    if not sys.stdin.isatty() or not sys.stdout.isatty() or os.environ.get("TERM") == "dumb":
        print("dashboard_tui requires an interactive terminal.", file=sys.stderr)
        return 1
    try:
        import curses
        if args.config:
            from yaml import YAMLError
        else:
            YAMLError = ValueError
    except ImportError as error:
        if error.name == "yaml":
            print('Prometheus mode requires PyYAML. Run: python3 -m pip install "PyYAML>=6.0,<7"', file=sys.stderr)
            return 1
        print(f"Missing dashboard dependency: {error}", file=sys.stderr)
        return 1
    try:
        curses.wrapper(live_metrics, curses, Dashboard(args))
    except KeyboardInterrupt:
        return 130
    except (curses.error, OSError, ValueError, KeyError, TypeError, YAMLError) as error:
        print(f"Could not open dashboard: {error}", file=sys.stderr)
        return 1
    return 0
