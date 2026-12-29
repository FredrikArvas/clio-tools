"""Tester för llm.create_text."""
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent.parent))

import commands  # noqa: E402
import llm  # noqa: E402


def _client(blocks: list, stop_reason: str = "end_turn") -> MagicMock:
    client = MagicMock()
    client.messages.create.return_value = MagicMock(content=blocks, stop_reason=stop_reason)
    return client


def _text(value: str) -> MagicMock:
    return MagicMock(type="text", text=value)


class CreateTextTest(unittest.TestCase):
    def _call(self, client):
        return llm.create_text(client, messages=[{"role": "user", "content": "Hej"}], max_tokens=100)

    def test_skips_thinking_block(self):
        client = _client([MagicMock(type="thinking"), _text(" Svaret. ")])
        self.assertEqual(self._call(client), "Svaret.")
        sent = client.messages.create.call_args[1]
        self.assertEqual(sent["model"], llm.MODEL_SONNET)
        self.assertEqual(sent["max_tokens"], 100 + llm.THINKING_HEADROOM_TOKENS)
        self.assertNotIn("system", sent)

    def test_truncated_reply_raises(self):
        with self.assertRaises(RuntimeError):
            self._call(_client([_text("Halvt sv")], stop_reason="max_tokens"))

    def test_refusal_raises(self):
        with self.assertRaises(RuntimeError):
            self._call(_client([], stop_reason="refusal"))

    def test_reply_without_text_raises(self):
        with self.assertRaises(RuntimeError):
            self._call(_client([MagicMock(type="thinking")]))


class CommandsCallTest(unittest.TestCase):
    """Hjälpkommandot går hela vägen till modellen (commands importerar från reply)."""

    def test_help_command_returns_model_text(self):
        client = _client([MagicMock(type="thinking"), _text("Hjälptext")])
        mail_item = MagicMock(sender="kund@example.com")
        with patch("reply._get_client", return_value=client), \
                patch("commands._admin_language", return_value="sv"):
            result = commands._cmd_help(mail_item, MagicMock())
        self.assertEqual(result.reply_body, "Hjälptext")


if __name__ == "__main__":
    unittest.main()
