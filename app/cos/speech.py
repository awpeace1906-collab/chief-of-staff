"""Text to speech on the server, with local Piper (docs/features/voice-and-messaging.md).

Needs the `voice` extra (`pip install -e '.[voice]'`, which includes piper-tts) and a Piper voice model: an
`.onnx` file with its `.onnx.json` beside it. Set COS_PIPER_VOICE to the `.onnx` path, or put one model in
`$COS_DATA_DIR/piper/`. Get one with `python -m piper.download_voices en_US-lessac-medium --data-dir <dir>`.
The voice loads once, on first use. Nothing spoken is stored: the audio goes straight back to the caller.
"""

import io
import os
import re
import threading
import wave
from pathlib import Path

MAX_CHARS = 1500
_voice = None
_voice_path = None
_lock = threading.Lock()


class SpeechUnavailable(RuntimeError):
    """piper-tts is not installed, or there is no voice model."""


def model_path() -> Path | None:
    p = os.environ.get("COS_PIPER_VOICE")
    if p:
        return Path(p) if Path(p).is_file() else None
    folder = Path(os.environ.get("COS_DATA_DIR") or "data") / "piper"
    found = sorted(folder.glob("*.onnx")) if folder.is_dir() else []
    return found[0] if found else None


def available() -> bool:
    try:
        import piper  # noqa: F401
    except ImportError:
        return False
    return model_path() is not None


def _load():
    global _voice, _voice_path
    path = model_path()
    if path is None:
        raise SpeechUnavailable("no Piper voice: set COS_PIPER_VOICE to an .onnx file (docs/setup/voice.md)")
    with _lock:
        if _voice is None or _voice_path != path:
            try:
                from piper import PiperVoice
            except ImportError as e:
                raise SpeechUnavailable("spoken replies need piper-tts: pip install -e '.[voice]'") from e
            try:
                _voice, _voice_path = PiperVoice.load(str(path)), path
            except Exception as e:  # a missing .onnx.json or a damaged model
                raise SpeechUnavailable(f"couldn't load the Piper voice {path.name}: {e.__class__.__name__}") from e
        return _voice


def plain(text: str) -> str:
    """What should be read aloud: no Markdown marks, links or list bullets."""
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text or "")     # [label](url) -> label
    t = re.sub(r"https?://\S+", "", t)                            # bare links aren't worth reading out
    t = re.sub(r"[*_`#>]+", "", t)
    t = re.sub(r"^\s*[-•]\s+", "", t, flags=re.M)
    t = re.sub(r"\s*\n+\s*", ". ", t.strip())
    t = re.sub(r"\.\s*\.", ".", t)
    return re.sub(r"\s{2,}", " ", t).strip()


def synthesize(text: str) -> bytes:
    """WAV audio of `text` (at most MAX_CHARS of it, as plain speech)."""
    words = plain(text)[:MAX_CHARS]
    if not words:
        raise ValueError("nothing to say")
    voice = _load()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        voice.synthesize_wav(words, w)
    return buf.getvalue()
