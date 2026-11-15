"""Compatibility command for the shared charts workflow."""
import sys


def main():
    from market_analysis.cli import main as cli_main

    return cli_main(["charts", *sys.argv[1:]])


if __name__ == "__main__":
    raise SystemExit(main())
