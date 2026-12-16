"""Record-and-transcribe voice for the demo UI: the logic, with no audio library imported here.

This is a thin layer, not a voice agent. A recording is turned into text that is put in the chat
textbox; the customer edits it and presses Send, and from there it is typed text (same input
guard, same graph). Speech output is the browser's own `speechSynthesis`.

Privacy rules kept here:
- the recording is deleted in a `finally` as soon as it was read, whatever happens;
- nothing about the audio or the text is logged: only the outcome and the error type;
- the transcript is masked with the input guard's `mask_input` before it is shown.
"""

import contextlib
import json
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
        size = os.path.getsize(path)
        if size == 0:  # a cancelled or empty recording is not an error: say nothing
            return Transcript("", "")
        if size > max_bytes:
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


@dataclass(frozen=True)
class RecordingUpdate:
    """What the page does when the recorder's value changes."""

    text: str  # the message box
    notice: str | None  # the voice notice; None = leave it as it is
    clear_recorder: bool  # empty the recorder (its audio was read and deleted)
    self_cleared: bool  # we emptied it: the next "recorder is empty" event is ours


def recording_changed(
    voice: Voice, clip_path: str | None, current_text: str, self_cleared: bool
) -> RecordingUpdate:
    """The Gradio handler for the recorder. The box is never overwritten by an empty result.

    - A recording: transcribe, delete it, empty the recorder.
    - The recorder became empty because we emptied it: change nothing (keep our notice).
    - The recorder became empty because the person pressed X: clear the voice notice.
    """
    if not clip_path:
        return RecordingUpdate(current_text, None if self_cleared else "", False, False)
    result = transcribe_clip(clip_path, voice.transcriber, voice.max_bytes, voice.max_seconds)
    return RecordingUpdate(result.text or current_text, result.message, True, True)


def message_text(content: object) -> str:
    """The text of a chat message. A handler that takes the Chatbot as input receives the
    content as a list of parts, [{"type": "text", "text": ...}], not as a string."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(message_text(part) for part in content)
    if isinstance(content, dict) and content.get("type") == "text":
        return str(content.get("text") or "")
    return ""  # files and other components are not read aloud


_MARKDOWN = (
    (re.compile(r"\[([^\]]*)\]\([^)]*\)"), r"\1"),  # [text](url) -> text
    (re.compile(r"[*_`#>]+"), ""),
)


def speech_text(history: list[dict]) -> str:
    """The last assistant answer, for the browser to read: no markdown, capped in length."""
    for message in reversed(history):
        if message.get("role") == "assistant":
            text = message_text(message.get("content"))
            for pattern, replacement in _MARKDOWN:
                text = pattern.sub(replacement, text)
            return " ".join(text.split())[:MAX_SPOKEN_CHARS]
    return ""


_TURKISH_LETTERS = re.compile(r"[çğıöşüÇĞİÖŞÜ]")
_TURKISH_WORDS = frozenset(
    {"ve", "bir", "için", "ne", "nedir", "kaç", "gün", "vade", "faiz", "mevduat", "hesap"}
    | {"bakiye", "lira", "getiri", "oran", "orani", "merhaba", "lütfen", "lutfen", "nasıl"}
    | {"nasil", "var", "yok", "bu", "şu", "ile", "mi", "mı", "olur", "olarak", "kac", "gun"}
)


def speech_language(text: str) -> str:
    """'tr-TR' if the text is Turkish (its letters or common words), otherwise 'en-US'."""
    if _TURKISH_LETTERS.search(text):
        return "tr-TR"
    words = re.findall(r"[a-z]+", text.lower())
    if sum(word in _TURKISH_WORDS for word in words) >= 2:
        return "tr-TR"
    return "en-US"


def speech_payload(history: list[dict]) -> str:
    """What the browser script receives: JSON with the text and its language, or '' if none."""
    text = speech_text(history)
    return json.dumps({"text": text, "lang": speech_language(text)}) if text else ""


# Runs in the browser, and is tested under Node with a fake speechSynthesis (tests/test_voice.py).
# It receives the JSON above and the checkbox. It returns the status line: it never contains the
# answer text, and nothing is written to the console. The voice rule: an exact language match
# (tr-TR, also written tr_TR), else the same language, local voices first; for Turkish with no
# Turkish voice it does not speak (an English voice would read it as gibberish). Some browser
# voices (Chrome's network voices) may send the text to a third party; we cannot control that.
SPEAK_JS = """
async (payload, on) => {
  const synth = window.speechSynthesis;
  if (!synth) { return on ? 'Speech output is not available in this browser.' : ''; }
  synth.cancel();
  if (!on) { return ''; }
  let item = {};
  try { item = JSON.parse(payload || '{}'); } catch (e) { item = {}; }
  if (!item.text) { return 'Nothing to read aloud yet.'; }
  const lang = item.lang || 'en-US';
  const norm = (s) => (s || '').toLowerCase().replace('_', '-');
  const pick = (all) => {
    const want = norm(lang);
    const exact = all.filter((v) => norm(v.lang) === want);
    const same = all.filter((v) => norm(v.lang).split('-')[0] === want.split('-')[0]);
    const pool = exact.length ? exact : same;
    return pool.find((v) => v.localService) || pool[0] || null;
  };
  let voices = synth.getVoices();
  if (!voices.length) {
    await new Promise((resolve) => {
      synth.addEventListener('voiceschanged', resolve, { once: true });
      setTimeout(resolve, 1500);
    });
    voices = synth.getVoices();
  }
  const voice = pick(voices);
  if (!voice && lang.startsWith('tr')) { return 'No Turkish voice on this device.'; }
  const utterance = new SpeechSynthesisUtterance(item.text);
  utterance.lang = lang;
  if (voice) { utterance.voice = voice; }
  return await new Promise((resolve) => {
    utterance.onstart = () => resolve('Speaking' + (voice ? ' with ' + voice.name : '') + '...');
    utterance.onerror = (e) => resolve('Speech failed: ' + ((e && e.error) || 'unknown'));
    setTimeout(() => resolve('Speech did not start.'), 3000);
    synth.speak(utterance);
  });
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
