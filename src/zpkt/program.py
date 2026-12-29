"""Where `zpkt` in Rust is (zpkt-daw/): `make rust` puts it beside this Python, as `zpkt-rust`."""

from __future__ import annotations

import os
import sys
from pathlib import Path

SWITCH = "ZPKT_DAW_RUST"  # `off`: Python does `zpkt daw`
OFF = ("off", "0", "no", "false")


def in_rust() -> Path | None:
    """The program, if it is there and does `zpkt daw`."""
    return None if os.environ.get(SWITCH, "").lower() in OFF else there()


def there() -> Path | None:
    """The program, whether or not it does `zpkt daw`: `ZPKT_PROGRAM`, or the one beside this Python. A script that starts
    it will do too, but not the command that Python installs."""
    file = Path(os.environ.get("ZPKT_PROGRAM") or Path(sys.prefix, "bin", "zpkt-rust"))
    try:
        with file.open("rb") as begins:
            return file if os.access(file, os.X_OK) and b"import main" not in begins.read(1000) else None
    except OSError:
        return None
