"""
Local text-to-speech via Piper.

Piper is a small, fully-offline neural TTS engine (VITS architecture,
exported to ONNX) that runs comfortably in real time on CPU alone — no
iGPU/CUDA needed, and voices are tens of MB each. Good fit for a laptop
demo where TTS just needs to read the agent's reply aloud.

Licensing note: the `piper-tts` package (OHF-Voice/piper1-gpl) is
GPL-3.0. Fine for running this as your own local/internal tool; if you
ever plan to distribute this app to others, that copyleft term applies —
see the package's license for what that requires.

Voice models: a "voice" is a pair of files, `<name>.onnx` (the model) and
`<name>.onnx.json` (its config) — e.g. en_US-lessac-medium. This module
downloads the configured voice automatically on first use into
TTS_VOICE_DIR (default "./voices") if it isn't already there, via
Piper's own download_voices helper — no manual download step needed.
Browse available voices: https://github.com/OHF-Voice/piper1-gpl
"""
import os
import io
import threading
import wave
from pathlib import Path

_voice = None
_voice_lock = threading.Lock()


def _voice_dir():
    d = Path(os.getenv("TTS_VOICE_DIR", "voices"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _get_voice():
    global _voice
    if _voice is None:
        with _voice_lock:
            if _voice is None:
                from piper import PiperVoice
                from piper.download_voices import download_voice

                voice_name = os.getenv("TTS_VOICE", "en_US-lessac-medium")
                voice_dir = _voice_dir()  # a pathlib.Path — download_voice()
                # does `download_dir / f"{voice_code}.onnx"`, which only
                # works with a Path, not a plain str (passing a str here
                # raises "unsupported operand type(s) for /: 'str' and 'str'")
                model_path = voice_dir / f"{voice_name}.onnx"

                if not model_path.exists():
                    download_voice(voice_name, voice_dir)

                _voice = PiperVoice.load(str(model_path))
    return _voice


def synthesize_wav_bytes(text):
    """Returns a complete WAV file as bytes for the given text — small
    enough (a sentence or two of agent reply) to just build in memory
    and send straight back over HTTP, no temp files needed."""
    voice = _get_voice()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav_file:
        # Current piper-tts API: plain .synthesize() returns a generator of
        # raw AudioChunk objects and does NOT write WAV headers - that's
        # what caused "# channels not specified" (the wave.Wave_write
        # object never got setnchannels/setframerate/setsampwidth called).
        # .synthesize_wav() is the one that writes a complete, valid WAV.
        voice.synthesize_wav(text, wav_file)
    return buf.getvalue()
