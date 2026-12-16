"""The Gradio demo: a chat tab and an approvals tab. Layout only; the actions are in
`ui_handlers.py`.

Usage: uv run python -m deposit_assistant.ui   (then open http://127.0.0.1:7860)

**Demo login, not real authentication.** See `ui_handlers.py` and docs/NOTES.md (Task 10).
The app listens on 127.0.0.1 unless UI_HOST says otherwise (a container opens it to all
interfaces, and then it logs a warning) and never opens a public share link.
"""

import logging
from typing import TYPE_CHECKING

import gradio as gr

from deposit_assistant.config import Settings, get_settings, is_loopback
from deposit_assistant.db import create_db_engine, create_session_factory
from deposit_assistant.graph import Assistant
from deposit_assistant.tools import BankTools
from deposit_assistant.ui_handlers import ORDER_COLUMNS, DemoApp

if TYPE_CHECKING:
    from deposit_assistant.voice import Voice

INTRO = """\
# Demo Bank deposit assistant
Fictional bank, synthetic data. **The login below is a demo, not real authentication:** anyone
who can open this page can pick a customer, and officers share one PIN.
"""


def build_app(app: DemoApp, voice: "Voice | None" = None) -> gr.Blocks:
    """The page. Every button calls one method of `app` with the server-side login state.

    `voice` (None = off) adds record-and-transcribe voice to the Chat tab only; when it is off
    nothing voice-related is imported.
    """
    with gr.Blocks(title="Demo Bank deposit assistant", analytics_enabled=False) as page:
        login = gr.State(None)  # the Login of this browser session, set only by the login buttons
        gr.Markdown(INTRO)
        who = gr.Markdown(app.who(None))

        with gr.Tab("Login"):
            with gr.Row():
                with gr.Column():
                    gr.Markdown("### Customer")
                    customer = gr.Dropdown(app.customer_choices(), label="Customer")
                    customer_button = gr.Button("Log in as customer", variant="primary")
                with gr.Column():
                    gr.Markdown("### Bank officer")
                    officer = gr.Dropdown(app.officer_choices(), label="Officer")
                    pin = gr.Textbox(label="Officer PIN", type="password")
                    officer_button = gr.Button("Log in as officer")
            login_message = gr.Markdown()
            logout_button = gr.Button("Log out")

        with gr.Tab("Chat"):
            banner = gr.Markdown()  # empty unless an order waits for approval
            chatbot = gr.Chatbot(label="Conversation", height=420)
            box = gr.Textbox(label="Your message", placeholder="Ask about rates, accounts, ...")
            with gr.Row():
                send = gr.Button("Send", variant="primary")
                refresh_chat = gr.Button("Refresh")
            notice = gr.Markdown()
            after_send = None
            if voice is not None:
                from deposit_assistant.voice_ui import build_voice_box

                after_send = build_voice_box(voice, box)

        with gr.Tab("Approvals"):
            gr.Markdown(
                "Officers only. Orders wait here until an officer other than the requester decides."
            )
            table = gr.Dataframe(
                headers=list(ORDER_COLUMNS), interactive=False, label="Pending orders"
            )
            picker = gr.Dropdown([], label="Order")
            with gr.Row():
                approve = gr.Button("Approve", variant="primary")
                reject = gr.Button("Reject")
                refresh_orders = gr.Button("Refresh")
            approval_message = gr.Markdown()

        def show_orders(state):
            rows, choices, message = app.pending(state)
            return rows, gr.Dropdown(choices=choices, value=None), message

        def on_customer(customer_id, current):
            state, message = app.login_customer(customer_id)
            state = state or current  # a failed attempt keeps the current login
            return state, message, app.who(state), app.history(state), app.banner(state)

        def on_officer(officer_id, pin_text, current):
            state, message = app.login_officer(officer_id, pin_text)
            state = state or current
            rows, choices, note = app.pending(state)
            return (
                state,
                message,
                app.who(state),
                "",  # the PIN box is cleared
                app.history(state),
                app.banner(state),
                rows,
                gr.Dropdown(choices=choices, value=None),
                note,
            )

        def on_logout():
            return None, "Logged out.", app.who(None), "", [], "", [], gr.Dropdown(choices=[]), ""

        def on_send(state, text):
            history, banner_text, message = app.chat(state, text)
            return history, banner_text, message, ""

        def on_refresh_chat(state):
            return app.history(state), app.banner(state)

        def on_decide(decision):
            def run(state, order_id):
                message, rows, choices = app.decide(state, order_id, decision)
                return message, rows, gr.Dropdown(choices=choices, value=None)

            return run

        customer_button.click(
            on_customer,
            [customer, login],
            [login, login_message, who, chatbot, banner],
        )
        officer_button.click(
            on_officer,
            [officer, pin, login],
            [login, login_message, who, pin, chatbot, banner, table, picker, approval_message],
        )
        logout_button.click(
            on_logout,
            None,
            [login, login_message, who, pin, chatbot, banner, table, picker, approval_message],
        )
        for trigger in (send.click, box.submit):
            sent = trigger(on_send, [login, box], [chatbot, banner, notice, box])
            if after_send is not None:
                after_send(sent, chatbot)
        refresh_chat.click(on_refresh_chat, [login], [chatbot, banner])
        refresh_orders.click(show_orders, [login], [table, picker, approval_message])
        approve.click(on_decide("approve"), [login, picker], [approval_message, table, picker])
        reject.click(on_decide("reject"), [login, picker], [approval_message, table, picker])
    return page


def launch(page: gr.Blocks, settings: Settings | None = None) -> None:
    """Serve the page on `UI_HOST:UI_PORT`. `share` is always False: no public link, ever."""
    settings = settings or get_settings()
    if not is_loopback(settings.ui_host):
        logging.getLogger("deposit_assistant").warning(
            "UI_HOST=%s is not a loopback address: this demo login is open to the network",
            settings.ui_host,
        )
    page.launch(server_name=settings.ui_host, server_port=settings.ui_port, share=False)


def main() -> None:
    logging.basicConfig(format="%(name)s %(message)s", level=logging.WARNING)
    logging.getLogger("deposit_assistant").setLevel(logging.INFO)
    settings = get_settings()
    bank = BankTools.from_settings()
    sessions = create_session_factory(create_db_engine(settings.db_path))
    pin = settings.officer_pin.get_secret_value() if settings.officer_pin else None
    app = DemoApp(Assistant(bank), bank, sessions, pin)
    if pin is None:
        print("OFFICER_PIN is not set: officer login (and so the approvals) is disabled.")
    voice = None
    if settings.voice_enabled:
        from deposit_assistant.voice import load_voice

        voice = load_voice(settings)
        if voice is None:
            print("VOICE_ENABLED is set but the voice packages are missing: voice stays off.")
    launch(build_app(app, voice), settings)


if __name__ == "__main__":
    main()
