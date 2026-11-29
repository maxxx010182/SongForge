"""Разбор ответа GPT-6.2 Sol: текст песни, без мыслей модели."""

from backend.services.kie_responses_client import _extract_text


def test_extracts_the_song_and_skips_reasoning():
    text = _extract_text(
        {
            "status": "completed",
            "output": [
                {
                    "type": "reasoning",
                    "summary": [{"type": "summary_text", "text": "думаю"}],
                },
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": "Куплет про двор"}],
                },
            ],
        }
    )
    assert text == "Куплет про двор"


def test_empty_when_only_reasoning():
    assert _extract_text({"output": [{"type": "reasoning", "summary": []}]}) == ""
