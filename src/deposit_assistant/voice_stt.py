"""Local speech-to-text with faster-whisper. The only module that touches the audio libraries.

Imported only when VOICE_ENABLED is true. The packages come from the optional `voice` extra, and
the model is loaded on the first recording, not at startup. Audio is decoded in memory and never
leaves the machine; the model files are downloaded once from the Hugging Face Hub (see README).
"""

import threading

from deposit_assistant.voice import ClipTooLong

SAMPLE_RATE = 16000


class FasterWhisperTranscriber:
    def __init__(self, model_name: str, language: str = "") -> None:
        self._model_name = model_name
        self._language = language or None  # None = detect the language
        self._model = None
        self._lock = threading.Lock()

    def _load(self):
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                # int8 on the CPU: the smallest memory use and fast enough for short clips.
                self._model = WhisperModel(self._model_name, device="cpu", compute_type="int8")
            return self._model

    def transcribe(self, path: str, max_seconds: float) -> str:
        from faster_whisper.audio import decode_audio

        audio = decode_audio(path, sampling_rate=SAMPLE_RATE)
        if len(audio) / SAMPLE_RATE > max_seconds:
            raise ClipTooLong
        # vad_filter drops silence, so a quiet clip gives no invented text.
        segments, _ = self._load().transcribe(audio, language=self._language, vad_filter=True)
        return " ".join(segment.text.strip() for segment in segments).strip()
