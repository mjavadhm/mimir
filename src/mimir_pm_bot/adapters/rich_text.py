"""Native Telegram rich messages for agent Markdown and literal status output."""

import unicodedata

from aiogram.types import InputRichBlockParagraph, InputRichMessage, RichMessage


def rich_text(text: str, *, literal: bool = False) -> InputRichMessage:
    rtl = any(unicodedata.bidirectional(char) in {"R", "AL"} for char in text)
    if literal:
        return InputRichMessage(blocks=[InputRichBlockParagraph(text=text)], is_rtl=rtl)
    return InputRichMessage(markdown=text, is_rtl=rtl)


def _read_text(node: object) -> str:
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(_read_text(child) for child in node)
    if not isinstance(node, dict):
        return ""
    text = "\n".join(
        part
        for key in (
            "label",
            "summary",
            "text",
            "expression",
            "alternative_text",
            "caption",
            "credit",
        )
        if (part := _read_text(node.get(key)))
    )
    for key in ("blocks", "items", "cells"):
        children = node.get(key)
        if isinstance(children, list):
            text = "\n".join(filter(None, (text, *(_read_text(child) for child in children))))
    url = node.get("url")
    if isinstance(url, str) and url != text:
        return f"{text} ({url})" if text else url
    return text


def read_rich_text(message: RichMessage) -> str:
    """Extract the readable content of a Telegram rich message for the transcript."""
    return _read_text(message.model_dump(exclude_none=True))
