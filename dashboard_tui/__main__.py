"""Run with python3 -m dashboard_tui or python3 dashboard_tui/."""
if not __package__:
    # Directory execution puts the package itself on sys.path, not its parent.
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dashboard_tui.app import main

if __name__ == "__main__":
    raise SystemExit(main())
