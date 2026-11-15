"""Compatibility command for the shared context workflow."""
import sys


def main():
    from market_analysis.cli import main as cli_main

    return cli_main(["context", *sys.argv[1:]])


if __name__ == "__main__":
    raise SystemExit(main())
