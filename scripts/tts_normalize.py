"""Conservative Marathi narration text normalization."""

import re
import unicodedata


NORMALIZER_VERSION = 1
NUMBER = re.compile(r"(?<![\w.])[\d०-९]+(?![\w.])")


def normalize(text: str) -> str:
    from num_to_words import num_to_word

    text = unicodedata.normalize("NFC", text)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"(?m)^\s*(?:[-*#]+|\d+[.)])\s+", "", text)
    text = text.replace("…", "...").replace("“", '"').replace("”", '"').replace("’", "'")

    def convert(match):
        number = int(match.group())
        if number > 99999:
            raise ValueError(f"Number exceeds supported normalization range: {match.group()}")
        return str(num_to_word(number, lang="mr"))

    text = NUMBER.sub(convert, text)
    text = "".join(char for char in text if unicodedata.category(char) not in ("So", "Cs"))
    return re.sub(r"\s+", " ", text).strip()
