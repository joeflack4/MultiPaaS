#!/usr/bin/env python3
"""Makes the dashboard's stylesheet from styles/dashboard.css with Tailwind's standalone program, which needs no Node.

    python3 scripts/build_css.py           # once
    python3 scripts/build_css.py --watch   # again after each change, while you work on a page

The program comes from Tailwind's release on GitHub, once, into .tools/. It runs only if its SHA-256 is the one below.
For another version, change VERSION and take the checksums from that release's sha256sums.txt.
"""
import hashlib
import platform
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

VERSION = "4.3.5"
PROGRAMS = {  # (system, machine): the file in the release, and its SHA-256
    ("Linux", "x86_64"): ("tailwindcss-linux-x64", "e47695cee3f0d90623a91f3939b08bdee610eb5ad99340adff9d4145b284d6cc"),
    ("Linux", "aarch64"): ("tailwindcss-linux-arm64", "ffcd0d21dbd7c605dc12743ff0c0b47debc963c86b399674084c1c8f2c96ecad"),
    ("Darwin", "arm64"): ("tailwindcss-macos-arm64", "f3f4f5d1727e2b693b8f1c9a1492b5dd87008c86ea286bee1589cb458e6235fc"),
    ("Darwin", "x86_64"): ("tailwindcss-macos-x64", "a63702686a3ed048b3135d84a73be49ea9d47f880c9b20e54b3ef60934ad8cdf"),
}
ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "styles" / "dashboard.css"
RESULT = ROOT / "agent_service" / "dashboard" / "static" / "style.css"


def checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def program() -> Path:
    key = (platform.system(), platform.machine())
    if key not in PROGRAMS:
        sys.exit(f"No Tailwind program is listed for {key[0]} on {key[1]}")
    name, expected = PROGRAMS[key]
    path = ROOT / ".tools" / f"{name}-{VERSION}"
    if path.exists() and checksum(path) == expected:
        return path
    path.parent.mkdir(exist_ok=True)
    part = path.with_suffix(".part")
    address = f"https://github.com/tailwindlabs/tailwindcss/releases/download/v{VERSION}/{name}"
    print(f"Downloading {address}", flush=True)
    if shutil.which("curl"):  # A Mac's own Python may lack the certificates that curl has. The image has no curl
        subprocess.run(["curl", "-fsSL", "--retry", "3", "-o", str(part), address], check=True)
    else:
        urllib.request.urlretrieve(address, part)
    if checksum(part) != expected:
        part.unlink()
        sys.exit(f"The downloaded {name} isn't the one that is pinned: its SHA-256 differs")
    part.chmod(0o755)
    part.replace(path)
    return path


if __name__ == "__main__":
    more = ["--watch"] if "--watch" in sys.argv[1:] else []
    sys.exit(subprocess.run([str(program()), "-i", str(SOURCE), "-o", str(RESULT), "--minify", *more]).returncode)
