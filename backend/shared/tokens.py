"""Estimate whether a text fits into the context of the model. Ollama cuts a longer prompt without an error."""
from __future__ import annotations

import os
import re

NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "8192"))
NUM_PREDICT = int(os.getenv("OLLAMA_NUM_PREDICT", "3000"))
# The rules and the description of the answer fields.
INSTRUCTIONS = 900
# Tokens that the task and its knowledge may take together.
PROMPT_BUDGET = max(1000, NUM_CTX - NUM_PREDICT - INSTRUCTIONS)


def estimate_tokens(text: str) -> int:
    """A careful estimate: about 4 characters per token in English, 2.5 in Cyrillic, fewer for digits and symbols."""
    other_letters = len(re.findall(r"[^\x00-\x7f]", text))
    symbols = len(re.findall(r"[^A-Za-z\s\u0080-\U0010ffff]", text))
    latin = len(text) - other_letters - symbols
    return int(latin / 3.8 + other_letters / 2.4 + symbols / 1.5) + 1
