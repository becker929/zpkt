"""Zero-pytest containerized audio capture and listening oracles for zpkt QA."""

from __future__ import annotations

from .capture import (
    WEBAUDIO_TAP_JS,
    AudioCaptureError,
    AudioCaptureSession,
    CaptureResult,
    PulseAudioRecorder,
    PulseVirtualSink,
    RollingAudioRecorder,
    WebAudioTap,
    is_pulseaudio_available,
    record_window,
    transcode_audio,
)
from .listen_oracles import (
    AudioHearingReport,
    BeforeAfterDiffReport,
    ClickEvent,
    ClickReport,
    ClippingReport,
    EnvelopeBucket,
    EnvelopeReport,
    Issue,
    SilenceReport,
    SpectralReport,
    StereoReport,
    analyze_wav,
    compare_wavs,
)

__all__ = [
    "WEBAUDIO_TAP_JS",
    "AudioCaptureError",
    "AudioCaptureSession",
    "AudioHearingReport",
    "BeforeAfterDiffReport",
    "CaptureResult",
    "ClickEvent",
    "ClickReport",
    "ClippingReport",
    "EnvelopeBucket",
    "EnvelopeReport",
    "Issue",
    "PulseAudioRecorder",
    "PulseVirtualSink",
    "RollingAudioRecorder",
    "SilenceReport",
    "SpectralReport",
    "StereoReport",
    "WebAudioTap",
    "analyze_wav",
    "compare_wavs",
    "is_pulseaudio_available",
    "record_window",
    "transcode_audio",
]
