"""Keeping secrets out of what an engine's command prints."""

import re
from collections.abc import Iterable

MASK = "***"


class SecretMask:
    """
    Replaces the secrets in a text that comes in chunks.

    Mutable so that a secret split between two chunks is still found: the end of a
    chunk that could be the start of a secret is held back until the next one, or
    until :meth:`flush`.
    """

    def __init__(self, secrets: Iterable[str]) -> None:
        """Mask every one of *secrets*, the longest first where two could match."""
        self._secrets = sorted({s for s in secrets if s}, key=len, reverse=True)
        self._pattern = (
            re.compile("|".join(map(re.escape, self._secrets)))
            if self._secrets
            else None
        )
        self._held = ""

    def feed(self, chunk: str) -> str:
        """Return the masked text that *chunk* completes."""
        if self._pattern is None:
            return chunk
        text = self._held + chunk
        masked: list[str] = []
        position = 0
        while True:
            match = self._pattern.search(text, position)
            end = match.start() if match else len(text)
            held_from = self._possible_start(text, position, end)
            if held_from is not None:
                masked.append(text[position:held_from])
                self._held = text[held_from:]
                break
            masked.append(text[position:end])
            if match is None:
                self._held = ""
                break
            masked.append(MASK)
            position = match.end()
        return "".join(masked)

    def flush(self) -> str:
        """Return what was held back, masked: no more text is coming."""
        held, self._held = self._held, ""
        return self._pattern.sub(MASK, held) if self._pattern is not None else held

    def _possible_start(self, text: str, start: int, end: int) -> int | None:
        """
        Return where the end of *text* could be the start of a longer secret.

        The first such place from *start* to *end* included, or ``None``.
        """
        longest = len(self._secrets[0])
        return next(
            (
                i
                for i in range(max(start, len(text) - longest + 1), end + 1)
                if i < len(text)
                and any(
                    len(s) > len(text) - i and s.startswith(text[i:])
                    for s in self._secrets
                )
            ),
            None,
        )
