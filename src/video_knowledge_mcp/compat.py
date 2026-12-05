"""The few places where Linux/macOS and Windows differ.

The rest of the code is shared. Modules read ``compat.IS_WINDOWS`` when they are
called, not when they are imported, so tests can exercise both branches on one OS.
"""

from __future__ import annotations

import os
import subprocess

IS_WINDOWS = os.name == "nt"

# Windows: start child processes without opening a console window (the server
# often runs from a GUI client). The value is fixed by the Win32 API.
CREATE_NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
