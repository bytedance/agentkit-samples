"""Select one of the two reviewed S03 image entrypoints."""

import os
import sys

component = os.environ.get("S03_COMPONENT", "agent")
entrypoint = {"backend": "/app/backend_app.py", "agent": "/app/runtime_app.py"}.get(
    component
)
if entrypoint is None:
    raise SystemExit("S03_COMPONENT_INVALID")
os.execv(sys.executable, [sys.executable, entrypoint])
