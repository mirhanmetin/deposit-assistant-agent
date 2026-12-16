# ruff: noqa: F811  (fixtures imported from test_graph are redefined as test arguments)
"""The demo UI's actions, without a browser, on the mocked model.

Only the Gemini SDK call is scripted (see test_graph.py); the graph, the checkpointer, the bank
tools and the database are real.
"""

import logging
from pathlib import Path

import pytest
from sqlalchemy import select
from test_graph import (  # noqa: F401  (fixtures)
    assistant,
    calls_tool,
    fake_api,
    fake_settings,  # autouse in test_graph: a fake API key
    routes,
    says,
)

import deposit_assistant.ui as ui
import deposit_assistant.ui_handlers as handlers
from deposit_assistant.agents.prompts import OTHER_REPLY
from deposit_assistant.agents.session import Session
from deposit_assistant.config import Settings
from deposit_assistant.db import DepositOrder, OrderStatus
from deposit_assistant.ui_handlers import NOT_CUSTOMER, NOT_OFFICER, DemoApp, Login

PIN = "correct-horse-7"


@pytest.fixture
def app(assistant, tools, sessions):
    return DemoApp(assistant, tools, sessions, PIN)


def customer(app, customer_id="C-1001") -> Login:
    login, message = app.login_customer(customer_id)
    assert login is not None, message
    return login


def officer(app, officer_id="OFF-02") -> Login:
    login, message = app.login_officer(officer_id, PIN)
    assert login is not None, message
    return login


def prepare_order(app, fake_api, login, amount="5000.00"):
    fake_api(
        routes("transaction"),
        calls_tool("prepare_deposit", amount=amount, term_days=181),
        says("Your order is waiting for approval."),
    )
    return app.chat(login, "Please open a 181-day deposit")


def order_status(sessions, customer_id):
    with sessions() as session:
        return session.scalars(
            select(DepositOrder.status).where(DepositOrder.customer_id == customer_id)
        ).one()


# --- login ---------------------------------------------------------------------------------


def test_the_customer_list_comes_from_the_database(app):
    labels = dict((value, label) for label, value in app.customer_choices())
    assert len(labels) == 20
    assert labels["C-1001"].startswith("C-1001 - ")
    assert app.officer_choices() == ["OFF-01", "OFF-02", "OFF-03"]


def test_a_customer_logs_in_and_each_login_has_its_own_thread(app):
    first, second = customer(app), customer(app)
    assert (first.role, first.user_id) == ("customer", "C-1001")
    assert first.thread_id != second.thread_id
    assert app.who(first) == "Logged in as **customer C-1001**"


@pytest.mark.parametrize("bad", [None, "", "C-9999", "OFF-01", "c-1001"])
def test_an_unknown_customer_is_refused(app, bad):
    login, message = app.login_customer(bad)
    assert login is None and message


def test_an_officer_needs_the_right_pin(app):
    login, _ = app.login_officer("OFF-01", PIN)
    assert (login.role, login.user_id) == ("officer", "OFF-01")
    for wrong in (None, "", "wrong", PIN + " ", PIN.upper(), PIN[:-1]):
        assert app.login_officer("OFF-01", wrong) == (None, "Wrong PIN.")


@pytest.mark.parametrize("bad", [None, "", "C-1001", "OFF-99", "off-01"])
def test_only_listed_officers_can_log_in_as_officers(app, bad):
    assert app.login_officer(bad, PIN)[0] is None


@pytest.mark.parametrize("unset", [None, ""])
def test_without_a_configured_pin_officer_login_is_disabled(assistant, tools, sessions, unset):
    app = DemoApp(assistant, tools, sessions, unset)
    for attempt in ("", "anything", "None"):
        login, message = app.login_officer("OFF-01", attempt)
        assert login is None and "disabled" in message


def test_the_pin_is_compared_in_constant_time(app, monkeypatch):
    calls = []
    real = handlers.hmac.compare_digest

    def spy(left, right):
        calls.append((left, right))
        return real(left, right)

    monkeypatch.setattr(handlers.hmac, "compare_digest", spy)
    app.login_officer("OFF-01", "a-wrong-pin")
    app.login_officer("OFF-01", PIN)
    assert calls == [(b"a-wrong-pin", PIN.encode()), (PIN.encode(), PIN.encode())]


def test_the_pin_is_never_logged_or_shown(app, caplog):
    caplog.set_level(logging.DEBUG)
    shown = [
        app.login_officer("OFF-01", "typed-wrong-pin")[1],
        app.login_officer("OFF-01", PIN)[1],
    ]
    assert "ui_login" in caplog.text  # something was logged...
    for secret in (PIN, "typed-wrong-pin"):
        assert secret not in caplog.text
        assert all(secret not in text for text in shown)


# --- chat ----------------------------------------------------------------------------------


def test_chat_returns_the_conversation_and_no_banner_without_an_order(app, fake_api):
    fake_api(routes("other"))
    login = customer(app)

    history, banner, notice = app.chat(login, "Hello there")

    assert history == [
        {"role": "user", "content": "Hello there"},
        {"role": "assistant", "content": OTHER_REPLY},
    ]
    assert (banner, notice) == ("", "")


def test_chat_masks_personal_data_before_it_is_stored_or_shown(app, fake_api):
    fake_api(routes("other"))
    history, _, _ = app.chat(customer(app), "My national ID is 12345678901")
    assert "12345678901" not in history[0]["content"]
    assert "[NATIONAL_ID]" in history[0]["content"]


def test_a_visible_banner_while_an_order_waits_for_approval(app, fake_api, sessions):
    login = customer(app)

    history, banner, notice = prepare_order(app, fake_api, login)

    assert history[-1] == {"role": "assistant", "content": "Your order is waiting for approval."}
    assert "waiting for approval" in banner and "5000.00 TRY" in banner
    assert "No money moves until a bank officer approves it." in banner
    assert app.banner(login) == banner  # and it stays on a refresh
    assert order_status(sessions, "C-1001") is OrderStatus.PENDING


@pytest.mark.parametrize("who", ["nobody", "officer"])
def test_only_a_logged_in_customer_can_chat(app, fake_api, who):
    requests = fake_api(routes("other"))
    login = None if who == "nobody" else officer(app)
    history, banner, notice = app.chat(login, "hello")
    assert (history, banner, notice) == ([], "", NOT_CUSTOMER)
    assert requests == []  # the model was never called


def test_an_empty_message_is_ignored(app, fake_api):
    requests = fake_api(routes("other"))
    assert app.chat(customer(app), "   ")[0] == []
    assert requests == []


def test_a_model_failure_is_a_notice_not_a_crash(app, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("secret request text")

    monkeypatch.setattr(app._assistant, "ask", boom)
    history, _, notice = app.chat(customer(app), "hello")
    assert history == [] and "went wrong" in notice
    assert "secret" not in notice


# --- two sessions never see each other -----------------------------------------------------


def test_two_logged_in_sessions_never_see_each_others_history(app, fake_api):
    fake_api(routes("other"))
    alice, bob = customer(app, "C-1001"), customer(app, "C-1002")

    app.chat(alice, "Alice private question")
    assert app.history(bob) == []  # Bob sees nothing of Alice's
    app.chat(bob, "Bob private question")

    alice_text = str(app.history(alice))
    bob_text = str(app.history(bob))
    assert "Alice private" in alice_text and "Bob private" not in alice_text
    assert "Bob private" in bob_text and "Alice private" not in bob_text


def test_a_thread_id_is_worthless_in_another_session(app, fake_api):
    fake_api(routes("other"))
    alice, bob = customer(app, "C-1001"), customer(app, "C-1002")
    app.chat(alice, "Alice private question")

    # Bob's session with Alice's thread id still reads Bob's (empty) conversation.
    stolen = Login("customer", "C-1002", alice.thread_id)
    assert app.history(stolen) == []
    app.chat(stolen, "Bob asks in Alice's thread")
    assert "Bob asks" not in str(app.history(alice))
    assert "Alice private" not in str(app.history(stolen))
    assert app.history(bob) == []


def test_logging_in_again_starts_an_empty_conversation(app, fake_api):
    fake_api(routes("other"))
    first = customer(app)
    app.chat(first, "first visit")
    second = customer(app)  # the same customer, a new login
    assert app.history(second) == []
    assert "first visit" in str(app.history(first))  # and the old thread is untouched


def test_officers_have_no_chat_history_to_read(app, fake_api):
    fake_api(routes("other"))
    alice = customer(app)
    app.chat(alice, "Alice private question")
    boss = officer(app)
    # An officer login with a customer's thread id reads nothing of it.
    assert app.history(Login("officer", "OFF-01", alice.thread_id)) == []
    assert app.history(boss) == []


# --- approvals -----------------------------------------------------------------------------


def test_an_officer_sees_pending_orders(app, fake_api):
    prepare_order(app, fake_api, customer(app, "C-1001"))
    rows, choices, notice = app.pending(officer(app))
    assert rows == [[rows[0][0], "C-1001", "5000.00", 181, "39.00", "C-1001"]]
    assert choices == [(f"#{rows[0][0]} C-1001 5000.00 TRY", rows[0][0])]
    assert notice == ""
    assert app.pending(officer(app, "OFF-03"))[0] == rows  # every officer sees the same queue


def test_the_queue_says_when_it_is_empty(app):
    assert app.pending(officer(app)) == ([], [], "No orders are waiting.")


def test_an_officer_approves_and_the_deposit_opens(app, fake_api, sessions):
    shopper = customer(app)
    prepare_order(app, fake_api, shopper)
    order_id = app.pending(officer(app))[0][0][0]

    message, rows, choices = app.decide(officer(app, "OFF-02"), order_id, "approve")

    assert "approved" in message and "was opened" in message
    assert (rows, choices) == ([], [])
    assert order_status(sessions, "C-1001") is OrderStatus.EXECUTED
    # Task 10b: the banner now reports the latest order from the database, not "gone".
    assert "waiting for approval" not in app.banner(shopper)
    assert "approved" in app.banner(shopper)


def test_an_officer_rejects(app, fake_api, sessions):
    prepare_order(app, fake_api, customer(app))
    order_id = app.pending(officer(app))[0][0][0]
    message, rows, _ = app.decide(officer(app), order_id, "reject")
    assert message == f"Order #{order_id} is rejected."
    assert rows == []
    assert order_status(sessions, "C-1001") is OrderStatus.REJECTED


def test_a_customer_login_cannot_decide_or_list_orders(app, fake_api, sessions):
    shopper = customer(app)
    prepare_order(app, fake_api, shopper)
    order_id = app.pending(officer(app))[0][0][0]

    assert app.pending(shopper) == ([], [], NOT_OFFICER)
    for decision in ("approve", "reject"):
        message, rows, choices = app.decide(shopper, order_id, decision)
        assert (message, rows, choices) == (NOT_OFFICER, [], [])
    assert app.decide(None, order_id, "approve")[0] == NOT_OFFICER
    assert order_status(sessions, "C-1001") is OrderStatus.PENDING


@pytest.mark.parametrize("who", ["C-1002", "OFF-99", "EMP-77"])
def test_a_non_officer_is_refused_even_with_a_forged_officer_login(app, fake_api, sessions, who):
    """Even a Login object that claims to be an officer is checked again by the tools."""
    prepare_order(app, fake_api, customer(app))
    order_id = app.pending(officer(app))[0][0][0]
    forged = Login("officer", who, "t")

    message, rows, _ = app.decide(forged, order_id, "approve")

    assert message.startswith("Refused:") and "not a bank officer" in message
    assert rows == []  # the forged login cannot list the queue either
    assert order_status(sessions, "C-1001") is OrderStatus.PENDING


def test_an_officer_cannot_approve_their_own_order(app, assistant, fake_api, sessions):
    """The requester is an officer's own id: the Maker-Checker rule still refuses."""
    fake_api(
        routes("transaction"),
        calls_tool("prepare_deposit", amount="5000.00", term_days=181),
        says("Your order is waiting for approval."),
    )
    assistant.ask(Session(user_id="OFF-01", customer_id="C-1003"), "t", "open a deposit")
    boss = officer(app, "OFF-01")
    order_id = app.pending(boss)[0][0][0]

    for decision in ("approve", "reject"):
        message, rows, _ = app.decide(boss, order_id, decision)
        assert message.startswith("Refused:")
        assert "must not be the person who requested it" in message
        assert len(rows) == 1  # still waiting
    assert order_status(sessions, "C-1003") is OrderStatus.PENDING
    # Another officer can decide it.
    assert "approved" in app.decide(officer(app, "OFF-02"), order_id, "approve")[0]


def test_deciding_twice_is_refused_the_second_time(app, fake_api):
    prepare_order(app, fake_api, customer(app))
    order_id = app.pending(officer(app))[0][0][0]
    app.decide(officer(app, "OFF-02"), order_id, "approve")
    message, _, _ = app.decide(officer(app, "OFF-03"), order_id, "reject")
    assert message.startswith("Refused:")


def test_no_order_picked_and_unknown_orders_are_refused(app):
    boss = officer(app)
    assert app.decide(boss, None, "approve")[0] == "Pick an order first."
    assert app.decide(boss, 9999, "approve")[0].startswith("Refused:")


# --- the page and the server ---------------------------------------------------------------


def test_the_page_builds_without_a_browser(app):
    page = ui.build_app(app)
    assert page.title == "Demo Bank deposit assistant"
    labels = {getattr(block, "label", None) for block in page.blocks.values()}
    assert {"Customer", "Officer", "Officer PIN", "Pending orders", "Order"} <= labels


def _launch_with(monkeypatch, settings, caplog):
    seen = {}
    monkeypatch.setattr(
        ui.gr.Blocks, "launch", lambda self, **kwargs: seen.update(kwargs), raising=True
    )
    with caplog.at_level(logging.WARNING, logger="deposit_assistant"):
        ui.launch(ui.gr.Blocks(), settings)
    return seen


def test_the_server_binds_to_localhost_only_and_never_shares(monkeypatch, caplog):
    seen = _launch_with(monkeypatch, Settings(_env_file=None), caplog)
    assert seen == {"server_name": "127.0.0.1", "server_port": 7860, "share": False}
    assert "not a loopback" not in caplog.text


def test_a_container_can_open_the_ui_but_it_warns_loudly_and_still_never_shares(
    monkeypatch, caplog
):
    settings = Settings(_env_file=None, ui_host="0.0.0.0", ui_port=7861)
    seen = _launch_with(monkeypatch, settings, caplog)
    assert seen == {"server_name": "0.0.0.0", "server_port": 7861, "share": False}
    assert "UI_HOST=0.0.0.0 is not a loopback address" in caplog.text


def test_the_source_never_opens_a_public_link_or_all_interfaces():
    source = Path(ui.__file__).read_text(encoding="utf-8")
    assert "share=True" not in source
    assert "0.0.0.0" not in source
    assert "analytics_enabled=False" in source


# --- Task 10b: the banner comes from the database -----------------------------------------


def test_the_banner_survives_a_discarded_pause_and_shows_the_decision(app, fake_api, sessions):
    login = customer(app)
    prepare_order(app, fake_api, login)
    fake_api(routes("other"))
    _, banner, _ = app.chat(login, "thanks")  # the paused thread is discarded
    assert "waiting for approval" in banner  # the order is still PENDING in the database

    app.decide(officer(app), 1, "approve")

    banner = app.banner(login)
    assert "waiting for approval" not in banner
    assert "#1" in banner and "approved" in banner.lower()


def test_the_banner_shows_a_rejection_and_nothing_for_a_customer_without_orders(
    app, fake_api, sessions
):
    login = customer(app)
    assert app.banner(login) == ""
    prepare_order(app, fake_api, login)
    app.decide(officer(app), 1, "reject")
    assert "rejected" in app.banner(login).lower()
    assert app.banner(customer(app, "C-1002")) == ""
