"""Push-to-talk voice for the demo UI: the logic, with no audio library imported here.

This is a thin layer, not a voice agent. A recording is turned into text that is put in the chat
textbox; the customer edits it and presses Send, and from there it is typed text (same input
guard, same graph). Speech output is the browser's own `speechSynthesis`.

Privacy rules kept here:
- the recording is deleted in a `finally` as soon as it was read, whatever happens;
- nothing about the audio or the text is logged: only the outcome and the error type;
- the transcript is masked with the input guard's `mask_input` before it is shown.
"""

import contextlib
import logging
import os
import re
from dataclasses import dataclass
from typing import Protocol

from deposit_assistant.config import Settings
from deposit_assistant.guardrails.input import mask_input

logger = logging.getLogger("deposit_assistant.voice")

MAX_TRANSCRIPT_CHARS = 2000  # same limit as the API's /chat message
MAX_SPOKEN_CHARS = 1500

MSG_UNAVAILABLE = "Voice input is not available right now. Please type your message."
MSG_NO_SPEECH = "No speech heard. Please try again or type your message."
MSG_TOO_LARGE = "That recording is too large. Please record a shorter message or type it."
MSG_NO_CLIP = "No recording received. Please try again or type your message."
MSG_SHORTENED = f"The transcript was shortened to {MAX_TRANSCRIPT_CHARS} characters."


class ClipTooLong(Exception):
    """The recording is longer than the allowed number of seconds."""


class Transcriber(Protocol):
    def transcribe(self, path: str, max_seconds: float) -> str:
        """Text of the audio file. Raise `ClipTooLong` if it is longer than `max_seconds`."""
        ...


@dataclass(frozen=True)
class Voice:
    """What the UI needs when voice is on."""

    transcriber: Transcriber
    max_bytes: int
    max_seconds: float


@dataclass(frozen=True)
class Transcript:
    text: str  # empty when there is nothing to show
    message: str  # a short plain message for the customer, empty when all went well


def transcribe_clip(path: str, transcriber: Transcriber, max_bytes: int, max_seconds: float):
    """Transcribe one recording. Never raises, and always deletes the file."""
    try:
        if os.path.getsize(path) > max_bytes:
            return Transcript("", MSG_TOO_LARGE)
        text = transcriber.transcribe(path, max_seconds)
    except ClipTooLong:
        return Transcript(
            "",
            f"That recording is longer than {max_seconds:g} seconds. Please "
            "record a shorter message or type it.",
        )
    except FileNotFoundError:
        return Transcript("", MSG_NO_CLIP)
    except Exception as error:
        # Only the type: the message of an error can quote a path or the text.
        logger.warning("voice_stt result=error error=%s", type(error).__name__)
        return Transcript("", MSG_UNAVAILABLE)
    finally:
        with contextlib.suppress(OSError):  # already gone: nothing to say, and no file name
            os.remove(path)

    text = mask_input(text.strip())
    if not text:
        logger.info("voice_stt result=empty")
        return Transcript("", MSG_NO_SPEECH)
    logger.info("voice_stt result=ok")
    if len(text) > MAX_TRANSCRIPT_CHARS:
        return Transcript(text[:MAX_TRANSCRIPT_CHARS], MSG_SHORTENED)
    return Transcript(text, "")


def on_recording(voice: Voice, clip_path: str | None, current_text: str) -> tuple[str, str]:
    """The Gradio handler: (textbox text, message). No recording leaves the box as it is."""
    if not clip_path:
        return current_text, ""
    result = transcribe_clip(clip_path, voice.transcriber, voice.max_bytes, voice.max_seconds)
    return result.text or current_text, result.message


_MARKDOWN = (
    (re.compile(r"\[([^\]]*)\]\([^)]*\)"), r"\1"),  # [text](url) -> text
    (re.compile(r"[*_`#>]+"), ""),
)


def speech_text(history: list[dict[str, str]]) -> str:
    """The last assistant answer, for the browser to read: no markdown, capped in length."""
    for message in reversed(history):
        if message.get("role") == "assistant":
            text = message.get("content") or ""
            for pattern, replacement in _MARKDOWN:
                text = pattern.sub(replacement, text)
            return " ".join(text.split())[:MAX_SPOKEN_CHARS]
    return ""


# Runs in the browser: the answer text is read by the browser's own voice. Some browser voices
# (for example Chrome's network voices) may send the text to a third party; that is outside our
# control. Returns the message shown under the checkbox.
SPEAK_JS = """
(text, on) => {
  if (!('speechSynthesis' in window)) {
    return on ? 'Speech output is not available in this browser.' : '';
  }
  window.speechSynthesis.cancel();
  if (!on || !text) { return ''; }
  const u = new SpeechSynthesisUtterance(text);
  u.lang = /[çğıöşüÇĞİÖŞÜ]/.test(text) ? 'tr-TR' : 'en-US';
  window.speechSynthesis.speak(u);
  return '';
}
"""


def load_voice(settings: Settings) -> Voice | None:
    """The voice setup, or None (with a log line) if the optional packages are missing."""
    try:
        from deposit_assistant.voice_stt import FasterWhisperTranscriber
    except ImportError:
        logger.warning("voice_enabled but the voice extra is not installed: uv sync --extra voice")
        return None
    transcriber = FasterWhisperTranscriber(settings.voice_stt_model, settings.voice_stt_language)
    return Voice(transcriber, settings.voice_max_bytes, settings.voice_max_seconds)
