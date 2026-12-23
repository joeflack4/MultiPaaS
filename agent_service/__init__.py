"""The service: the web side of multipaas.engine."""
import importlib.util
import sys
from pathlib import Path

# From a checkout without the package installed, the engine is next door. The image installs it
if not importlib.util.find_spec("multipaas"):
    sys.path.append(str(Path(__file__).resolve().parent.parent / "packages" / "python" / "src"))
