"""The Gradio widgets for voice. Imported only when voice is on; used only in the Chat tab."""

import gradio as gr

from deposit_assistant.voice import SPEAK_JS, Voice, on_recording, speech_text


def build_voice_box(voice: Voice, box: gr.Textbox):
    """A microphone that fills `box` (never sends) and a 'read answers aloud' checkbox.

    Returns `after_send(event, chatbot)`, which chains the spoken answer after a chat event.
    """
    with gr.Accordion("Voice (push to talk)", open=False):
        gr.Markdown(
            "Record a short message: the text appears in the box above for you to check, edit "
            "and send. This is not a live voice assistant."
        )
        mic = gr.Audio(
            sources=["microphone"],
            type="filepath",
            label=f"Record (up to {voice.max_seconds:g} s)",
            format="wav",
        )
        speak = gr.Checkbox(label="Read answers aloud (browser voice)", value=False)
        status = gr.Markdown()
        spoken = gr.Textbox(visible="hidden")  # stays in the page, so the JS can read it
        seen = gr.State(0)  # answers already offered to the browser

    def transcribe(clip_path, current):
        if not clip_path:  # the recorder was emptied below: keep the box and the message
            return gr.skip(), gr.skip(), gr.skip()
        text, message = on_recording(voice, clip_path, current)
        return text, message, None  # None empties the recorder

    mic.change(transcribe, [mic, box], [box, status, mic], show_progress="minimal")

    def prepare(history, count):
        answers = sum(1 for m in history if m["role"] == "assistant")
        return (speech_text(history) if answers > count else ""), answers

    def after_send(event, chatbot: gr.Chatbot) -> None:
        event.then(prepare, [chatbot, seen], [spoken, seen], show_progress="hidden").then(
            None, [spoken, speak], [status], js=SPEAK_JS
        )

    speak.change(None, [spoken, speak], [status], js=SPEAK_JS)
    return after_send
