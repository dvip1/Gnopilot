#!/usr/bin/python3
"""Executable entry point for Gnopilot."""
import sys

if __name__ == "__main__" and sys.argv[1:2] == ["--doctor"]:
    from gnopilot.doctor import main
    sys.exit(main(sys.argv[2:]))

from gnopilot.launcher import main

if __name__ == "__main__":
    sys.exit(main())
