"""Nuitka compilation entry point for the packaged `reclaim.exe`.

Nuitka compiles a script, not a console_scripts entry point reference — this thin wrapper is
the only thing that exists so a real script path can be handed to it. Mirrors
`reclaim.cli:main` exactly; kept out of `src/reclaim/` since it is packaging plumbing, not
library code.
"""

from __future__ import annotations

import sys

if __name__ == "__main__":
    # ADR-0052: the tray is dispatched BEFORE `reclaim.cli` is imported. That module pulls in the
    # scanner, the config models and the rest of the CLI, which would put the always-on tray
    # over its RAM budget and break its "never loads the scanner" rule.
    if len(sys.argv) > 1 and sys.argv[1] == "tray":
        from reclaim.tray import main as tray_main

        sys.exit(tray_main(sys.argv[2:]))
    from reclaim.cli import main

    sys.exit(main())
