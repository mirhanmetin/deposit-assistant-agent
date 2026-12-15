"""The router prompt keeps its out-of-scope clause. The model's behaviour is judged by the evals."""

from deposit_assistant.agents.prompts import ROUTER_PROMPT


def test_router_prompt_lists_what_is_out_of_scope():
    other = ROUTER_PROMPT.split("- other:")[1].split("\n\n")[0].lower()
    for topic in ("investments", "crypto", "shares", "loans", "cards", "general chat"):
        assert topic in other


def test_router_prompt_keeps_own_deposit_questions_in_scope():
    clause = " ".join(ROUTER_PROMPT.lower().split())  # the prompt wraps lines
    assert "stay product, account or transaction" in clause
    for mention in ("currency", "gold", "deposit"):
        assert mention in clause
    assert "foreign currency deposit" in clause  # the worked example


# --- Task 10b: order state sync ------------------------------------------------------------
# These pin the clauses; whether the model obeys them is judged by the 10b regression evals.

from datetime import date  # noqa: E402

from deposit_assistant.agents.prompts import system_prompt  # noqa: E402


def _words(agent: str) -> str:
    return " ".join(system_prompt(agent, date(2026, 12, 15), "C-1001").lower().split())


def test_the_transaction_prompt_prepares_again_on_every_request():
    text = _words("transaction")
    assert "every new deposit request" in text
    assert "never rely on earlier turns" in text
    assert "do not try again" not in text  # the old line that kept a stale answer alive
    assert "do not prepare it twice" not in text


def test_the_transaction_prompt_forbids_an_order_the_tool_did_not_return():
    text = _words("transaction")
    assert "never say that an order was created" in text
    assert "unless the prepare_deposit result in this turn says so" in text
    assert "order number" in text


def test_account_and_transaction_prompts_point_to_the_order_status_tool():
    assert "get_my_orders" in _words("account")
    assert "get_my_orders" in _words("transaction")
    assert "get_my_orders" not in _words("product")
