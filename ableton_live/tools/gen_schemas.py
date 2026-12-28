"""Writes zpkt.ableton_live's contracts in lib/contracts. The logic lives in zpkt.ableton_live.schemas; this path stays for the old command.

uv run python ableton_live/tools/gen_schemas.py
"""

from zpkt.ableton_live.schemas import *  # noqa: F403
from zpkt.ableton_live.schemas import write_all

if __name__ == "__main__":
    write_all()
