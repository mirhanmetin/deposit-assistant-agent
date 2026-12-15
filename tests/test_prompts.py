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
