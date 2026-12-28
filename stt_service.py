"""
Local speech-to-text via faster-whisper.

Runs entirely on CPU (no CUDA/iGPU driver setup needed) using CTranslate2
under the hood — meaningfully faster and lighter on RAM than the
reference openai-whisper implementation for the same model size, which
is why this app uses it instead.

Model size vs. speed/accuracy trade-off (all run fine on a modern laptop
CPU; pick via STT_MODEL_SIZE in .env):
  tiny   - fastest, least accurate. Fine for short, clear English.
  base   - good default for a support-chat use case. (default here)
  small  - noticeably better accuracy, still comfortably real-time on CPU.
  medium - best accuracy, slower — only if your CPU has headroom to spare.

The model is downloaded automatically from Hugging Face on first use
(cached under ~/.cache/huggingface) — nothing to download by hand.

INT8 quantization (STT_COMPUTE_TYPE=int8, the default) roughly halves
memory and speeds up CPU inference vs float32, with a small accuracy
trade-off that's not noticeable for a support-chat use case like this.
"""
import os
import threading

_model = None
_model_lock = threading.Lock()


def _get_model():
    global _model
    if _model is None:
        with _model_lock:
            if _model is None:
                from faster_whisper import WhisperModel

                size = os.getenv("STT_MODEL_SIZE", "base")
                compute_type = os.getenv("STT_COMPUTE_TYPE", "int8")
                device = os.getenv("STT_DEVICE", "cpu")
                _model = WhisperModel(size, device=device, compute_type=compute_type)
    return _model


def transcribe(audio_path, language=None):
    """Returns the transcribed text (str) for the audio file at
    audio_path. Accepts whatever ffmpeg can read (webm/ogg/wav/mp3/...) —
    faster-whisper shells out to ffmpeg internally for decoding, so
    ffmpeg must be installed on the host (`apt install ffmpeg` on
    Ubuntu)."""
    model = _get_model()
    segments, _info = model.transcribe(
        audio_path,
        language=language or os.getenv("STT_LANGUAGE") or None,
        vad_filter=True,  # skip silence — shorter, cleaner transcripts from a mic recording
    )
    return " ".join(seg.text.strip() for seg in segments).strip()
