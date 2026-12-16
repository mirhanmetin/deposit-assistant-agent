"""The Gradio widgets for voice. Imported only when voice is on; used only in the Chat tab."""

import gradio as gr

from deposit_assistant.voice import SPEAK_JS, Voice, recording_changed, speech_payload


def build_voice_box(voice: Voice, box: gr.Textbox):
    """A recorder that fills `box` (never sends) and a 'read answers aloud' checkbox.

    Returns `after_send(event, chatbot)`, which chains the spoken answer after a chat event.
    """
    with gr.Accordion("Voice (record and transcribe)", open=False):
        gr.Markdown(
            "Click the microphone to start recording and click again to stop. The text appears in "
            "the box above for you to check, edit and send. This is not a live voice assistant."
        )
        mic = gr.Audio(
            sources=["microphone"],
            type="filepath",
            label=f"Record (up to {voice.max_seconds:g} s)",
            format="wav",
        )
        notice = gr.Markdown()  # the transcript's notice: no speech, too long, unavailable
        speak = gr.Checkbox(label="Read answers aloud (browser voice)", value=False)
        speech_status = gr.Markdown()  # set by the browser script: speaking, failed, no voice
        spoken = gr.Textbox(visible="hidden")  # stays in the page, so the script can read it
        seen = gr.State(0)  # answers already offered to the browser
        self_cleared = gr.State(False)  # the recorder was emptied by us, not by the person

    def on_mic(clip_path, current, ours):
        update = recording_changed(voice, clip_path, current, ours)
        return (
            update.text if update.text != current else gr.skip(),
            gr.skip() if update.notice is None else update.notice,
            None if update.clear_recorder else gr.skip(),
            update.self_cleared,
        )

    mic.change(
        on_mic, [mic, box, self_cleared], [box, notice, mic, self_cleared], show_progress="minimal"
    )

    def prepare(history, count):
        answers = sum(1 for m in history if m["role"] == "assistant")
        return (speech_payload(history) if answers > count else ""), answers

    def after_send(event, chatbot: gr.Chatbot) -> None:
        event.then(prepare, [chatbot, seen], [spoken, seen], show_progress="hidden").then(
            None, [spoken, speak], [speech_status], js=SPEAK_JS
        )

    speak.change(None, [spoken, speak], [speech_status], js=SPEAK_JS)
    return after_send
