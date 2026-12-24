"""The service: the web side of multipaas.engine."""
import importlib.util
import sys
import time
from pathlib import Path

BEGAN = time.monotonic()  # Before the slow imports, to measure how long a start takes

# From a checkout without the package installed, the engine is next door. The image installs it
if not importlib.util.find_spec("multipaas"):
    sys.path.append(str(Path(__file__).resolve().parent.parent / "packages" / "python" / "src"))
