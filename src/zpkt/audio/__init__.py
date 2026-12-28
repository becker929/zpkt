"""zpkt.audio: measuring renders.

Profiles with an embedding, a reference corpus, and the calibrated meters in zpkt.audio.meters (once `mlab`).
"""

from .analyzer import analyze
from .models import AudioProfile

__all__ = ["AudioProfile", "analyze"]
