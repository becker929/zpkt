"""The Studio adapter: the music pages that once had a server each, on the app's one server, and a homepage at "/".

The pages and the folders they read are Anthony's own, so they live in contrib/studio/studio.py (ZPKT_STUDIO names
another file). That file defines `mount(mounts)`, which adds its pages (zpkt.app.legacy) and sets the home, and
returns the prefixes it added. No such file: nothing is added and "/" still opens the app. A page that cannot be
loaded is left out with its reason printed; it never stops the app.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType

from zpkt.app.adapters import AdapterSpec, AppContext

ENV = "ZPKT_STUDIO"


def studio_file() -> Path:
    named = os.environ.get(ENV, "").strip()
    if named:
        return Path(named).expanduser()
    return Path(__file__).resolve().parents[4] / "contrib" / "studio" / "studio.py"


def load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location("zpkt_studio", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["zpkt_studio"] = module
    spec.loader.exec_module(module)
    return module


class StudioAdapter:
    name = "studio"

    def __init__(self, context: AppContext, path: Path | None = None) -> None:
        self.context = context
        self.path = path or studio_file()
        self.prefixes: list[str] = []

    def start(self) -> None:
        if not self.path.is_file():
            return
        try:
            module = load(self.path)
            self.prefixes = list(module.mount(self.context.desk.mounts))
        except Exception as exc:  # the studio is extra: the app runs without it
            print(f"zpkt app: studio: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)

    def stop(self) -> None:
        for prefix in self.prefixes:
            self.context.desk.mounts.remove(prefix)
        self.context.desk.mounts.set_home(None)


def make(context: AppContext) -> StudioAdapter:
    return StudioAdapter(context)


ADAPTER = AdapterSpec("studio", make)
