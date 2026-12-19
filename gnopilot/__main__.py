"""Allow running Gnopilot via `python3 -m gnopilot`."""
import sys

if sys.argv[1:2] == ["--doctor"]:
    from .doctor import main
    sys.exit(main(sys.argv[2:]))

from .launcher import main

sys.exit(main())
