"""
llm.py — modellval och Claude-anrop för clio-agent-mail

Byt modell här när en modell avvecklas:
https://platform.claude.com/docs/en/about-claude/model-deprecations
"""
import logging

logger = logging.getLogger(__name__)

MODEL_SONNET = "claude-sonnet-5-6"
MODEL_HAIKU = "claude-haiku-4-5-20251001"

EFFORT = "low"
# Sonnet 5.6 kan alltid tänka, och tänkandet räknas in i max_tokens.
THINKING_HEADROOM_TOKENS = 2048


def create_text(client, *, messages: list, max_tokens: int, system: str = None) -> str:
    """
    Anropar MODEL_SONNET och returnerar svarstexten.

    max_tokens avser svarstexten; utrymme för tänkande läggs till här.
    Kastar RuntimeError vid vägran, avkortat svar eller tomt svar, så att
    ett halvt svar aldrig skickas.
    """
    extra = {"system": system} if system is not None else {}
    response = client.messages.create(
        model=MODEL_SONNET,
        max_tokens=max_tokens + THINKING_HEADROOM_TOKENS,
        output_config={"effort": EFFORT},
        messages=messages,
        **extra,
    )
    logger.info(
        "Claude %s: %s in-tokens, %s ut-tokens",
        MODEL_SONNET, response.usage.input_tokens, response.usage.output_tokens,
    )
    if response.stop_reason in ("refusal", "max_tokens"):
        raise RuntimeError(f"Claude gav inget komplett svar (stop_reason={response.stop_reason})")

    # Svaret kan börja med tänkandeblock, så läs blocken efter typ.
    text = "".join(block.text for block in response.content if block.type == "text").strip()
    if not text:
        raise RuntimeError(f"Claude svarade utan text (stop_reason={response.stop_reason})")
    return text
