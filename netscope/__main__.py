import argparse
import sys

from .ui import App


def main() -> int:
    ap = argparse.ArgumentParser(prog="netscope", description="Wi-Fi / network analyzer with tray icon")
    ap.add_argument("-i", "--iface", help="interface to monitor (default: the default-route interface)")
    ap.add_argument("--hidden", action="store_true", help="start minimized to the tray")
    args = ap.parse_args()
    return App(args.iface).run(start_hidden=args.hidden)


if __name__ == "__main__":
    sys.exit(main())
