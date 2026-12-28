"""How much memory of this machine nobody uses, as Activity Monitor counts it. What `zpkt.daw.keep` holds of a song goes
by it: a machine that starts to swap loses more time than any open plug-in saves."""

import os
import re
import subprocess
import time
from pathlib import Path

FRESH_S = 0.5  # asked again this soon, it is the same answer
_last: tuple[float, int] = (0.0, 0)


def total() -> int:
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")


def unused(fresh_s: float = FRESH_S) -> int:
    """Bytes that a program may take without another one's being swapped or compressed. All of it where nobody says."""
    global _last
    at, found = _last
    if not at or time.monotonic() - at > fresh_s:
        found = _look()
        _last = (time.monotonic(), found)
    return found


def _look() -> int:
    try:
        said = Path("/proc/meminfo").read_text()
        return 1024 * int(re.findall(r"MemAvailable:\s+(\d+) kB", said)[0])
    except (OSError, IndexError):
        pass
    try:
        said = subprocess.run(["/usr/bin/vm_stat"], capture_output=True, text=True, timeout=5, check=True).stdout
        return total() - in_use(said)
    except (OSError, subprocess.SubprocessError, KeyError, IndexError):
        return total()


def in_use(said: str) -> int:
    """What macOS's `vm_stat` says is in use: what programs hold and could not read again from a file, what the system
    has, and what is compressed. The files that it remembers are not."""
    page = int(re.findall(r"page size of (\d+) bytes", said)[0])
    count = {name.strip(' "'): int(pages) for name, pages in re.findall(r"^(.+?):\s+(\d+)\.?$", said, re.MULTILINE)}
    held = count["Anonymous pages"] - count["Pages purgeable"]
    return page * (held + count["Pages wired down"] + count["Pages occupied by compressor"])
