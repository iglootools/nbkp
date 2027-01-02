"""
Whether two lists of rclone's filter rules can both let the same file through.

docs/internals.md, "Sharing a Folder on a Service".
"""

import re
import string
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cache, lru_cache, reduce
from itertools import groupby, product
from unicodedata import combining, normalize

_MOST_STATES = 50_000
"""How many pairs of states to look at before giving up: a few seconds."""


class UnreadableFiltersError(Exception):
    """
    nbkp cannot tell which files some rules let through.

    *rule* is the one it does not read, or empty when there is too much to compare.
    """

    def __init__(self, rule: str = "") -> None:
        """Build the error from the rule, if it is one."""
        super().__init__(rule)
        self.rule = rule


@dataclass(frozen=True)
class FilterRules:
    """The filter rules of a sync, as rclone takes them, in order."""

    rules: tuple[str, ...] = ()
    ignores_case: bool = False
    """Whether rclone gets ``--ignore-case``."""


def find_common_file(
    first: FilterRules,
    second: FilterRules,
) -> tuple[str, str] | None:
    """
    Return the paths of a file that both lists of rules let through, or ``None``.

    The first list lets the first path through, and the second one the second. They are
    the same, unless the only such files have names that differ by case, or by how their
    accents are encoded: some storage takes these for one file.

    ``None`` is a proof for every name without a line break, which rclone's ``**`` does
    not match. Raises :class:`UnreadableFiltersError` when nbkp cannot tell.
    """
    # One search for both orders, as each sync is compared with the other.
    if (second.rules, second.ignores_case) < (first.rules, first.ignores_case):
        found = _find_common_file(second, first)
        return found and (found[1], found[0])
    return _find_common_file(first, second)


@lru_cache(maxsize=1024)
def _find_common_file(
    first: FilterRules,
    second: FilterRules,
) -> tuple[str, str] | None:
    filters = (_read_rules(first), _read_rules(second))
    texts = _same_texts([f.characters for f in filters])
    found = _search(*filters, texts)
    return found and (
        _search(*filters, [(text, same) for text, same in texts if text == same])
        or found
    )


def _search(
    first: _Filter,
    second: _Filter,
    texts: Iterable[tuple[str, str]],
) -> tuple[str, str] | None:
    """Return the shortest paths, made of *texts*, that the filters let through."""
    start = (first.start, second.start, "")
    found = {start}
    queue = deque([(start, ("", ""))])
    while queue:
        (left, right, name), paths = queue.popleft()
        if name not in _NOT_NAMES and _lets_through(left) and _lets_through(right):
            return _shown(paths[0]), _shown(paths[1])
        for text, same_text in texts:
            if (
                (after := _after(name, text)) is not None
                and (new_left := _read(left, text)) is not None
                and (new_right := _read(right, same_text)) is not None
                and (state := (new_left, new_right, after)) not in found
            ):
                found.add(state)
                queue.append((state, (paths[0] + text, paths[1] + same_text)))
        if len(found) > _MOST_STATES:
            raise UnreadableFiltersError
    return None


_NOT_NAMES = frozenset({"", ".", ".."})


def _after(name: str, text: str) -> str | None:
    """
    Return the last name of a path, once *text* is added to its *name*.

    Only as much of it as tells whether it can be a name. ``None`` when it cannot.
    """
    if text == "/":
        return None if name in _NOT_NAMES else ""
    return longer if (longer := name + text) in _NOT_NAMES else "a"


# The pattern of a rule, as an automaton.


@dataclass(frozen=True)
class _Characters:
    """Those a pattern takes in one place: *listed*, or all others if *negated*."""

    listed: frozenset[str] = frozenset()
    negated: bool = False

    def has(self, character: str) -> bool:
        return (character in self.listed) is not self.negated


_ANY = _Characters(negated=True)
_ANY_IN_NAME = _Characters(frozenset("/"), negated=True)


@dataclass(frozen=True, eq=False)
class _State:
    """A place in a pattern: what it takes next, and where that leads."""

    takes: _Characters
    then: frozenset[_State]
    repeats: bool = False

    @property
    def takes_all(self) -> bool:
        """Whether the pattern matches whatever comes."""
        return self.repeats and self.takes == _ANY and _END in self.then


_END = _State(_Characters(), frozenset())
"""Where a pattern has matched."""

type _Part = _Characters | _Repeated | _Choice


@dataclass(frozen=True)
class _Repeated:
    takes: _Characters


@dataclass(frozen=True)
class _Choice:
    options: tuple[tuple[_Part, ...], ...]


def _link(parts: Sequence[_Part], then: frozenset[_State]) -> frozenset[_State]:
    """Return where to start to match *parts*, and then what *then* does."""
    for part in reversed(parts):
        match part:
            case _Characters():
                then = frozenset({_State(part, then)})
            case _Repeated(takes=takes):
                then = then | {_State(takes, then, repeats=True)}
            case _Choice(options=options):
                then = frozenset[_State]().union(*(_link(o, then) for o in options))
    return then


# What each rule of a list has matched so far: whether it includes, and its states.
# Rules that cannot match any more are left out.
type _Progress = tuple[tuple[bool, frozenset[_State]], ...]


@dataclass(frozen=True)
class _Filter:
    start: _Progress
    characters: frozenset[_Characters]


def _read_rules(filters: FilterRules) -> _Filter:
    parsed = [
        (
            rule.startswith("+"),
            tuple(_any_case(_parse(rule)) if filters.ignores_case else _parse(rule)),
        )
        for rule in filters.rules
    ]
    return _Filter(
        tuple(
            (includes, _link(parts, frozenset({_END}))) for includes, parts in parsed
        ),
        frozenset(c for _, parts in parsed for c in _characters_in(parts)),
    )


@cache
def _cases() -> Mapping[str, list[str]]:
    """Return the characters that are the same but for case, such as ``k`` and ``K``."""
    ordered = sorted(map(chr, range(0x1F000)), key=str.casefold)
    return {same: list(cases) for same, cases in groupby(ordered, key=str.casefold)}


def _any_case(parts: Iterable[_Part]) -> Iterator[_Part]:
    for part in parts:
        match part:
            case _Characters(listed=listed, negated=negated):
                cased = (c for a in listed for c in (a, *_cases()[a.casefold()]))
                yield _Characters(frozenset(cased), negated)
            case _Repeated():
                yield part
            case _Choice(options=options):
                yield _Choice(tuple(tuple(_any_case(option)) for option in options))


def _characters_in(parts: Iterable[_Part]) -> Iterator[_Characters]:
    for part in parts:
        match part:
            case _Characters():
                yield part
            case _Repeated(takes=takes):
                yield takes
            case _Choice(options=options):
                for option in options:
                    yield from _characters_in(option)


def _lets_through(progress: _Progress) -> bool:
    """Return what the first rule that matches says, and that it does if none does."""
    return next((includes for includes, states in progress if _END in states), True)


def _read(progress: _Progress, text: str) -> _Progress | None:
    """Return *progress* after *text*, ``None`` if no file below is let through."""
    # What no rule names next leads to one place, which is then found once.
    first = text[0] if text[0] in _named_next(progress) else _OTHER
    return _read_text(progress, first + text[1:])


@lru_cache(maxsize=100_000)
def _named_next(progress: _Progress) -> frozenset[str]:
    """Return the characters that some rule tells from the others, where it is."""
    return frozenset[str]().union(
        *(state.takes.listed for _, states in progress for state in states),
    )


@lru_cache(maxsize=100_000)
def _read_text(progress: _Progress, text: str) -> _Progress | None:
    after = reduce(_read_character, text, progress)
    last = next(
        (
            position
            for position, (_, states) in enumerate(after)
            if any(state.takes_all for state in states)
        ),
        None,
    )
    if last is None:
        # The rule that lets through what no other matches.
        return (*after, (True, _EVERYTHING))
    decisive = after[: last + 1]
    return decisive if any(includes for includes, _ in decisive) else None


def _read_character(progress: _Progress, character: str) -> _Progress:
    return tuple(
        (includes, after)
        for includes, states in progress
        if (after := _after_character(states, character))
    )


def _after_character(
    states: frozenset[_State],
    character: str,
) -> frozenset[_State]:
    return frozenset(
        following
        for state in states
        if state is not _END and state.takes.has(character)
        for following in (state.then | {state} if state.repeats else state.then)
    )


_EVERYTHING = _link([_Repeated(_ANY)], frozenset({_END}))


# rclone's syntax: https://rclone.org/filtering/#pattern-syntax

_TOKEN = re.compile(
    r"\\(?P<escaped>[!-/:-@\[-`{-~])"
    # Not a negated one, which takes slashes in some versions of rclone.
    r"|\[(?P<listed>[^]\[\\!^][^]\[\\]*)\]"
    r"|(?P<stars>\*{1,2})(?!\*)"
    r"|(?P<special>[?{},])"
    r"|(?P<plain>[^\\\[\]*])",
)
_LISTED = re.compile(r"(?P<first>[ -~])(?:-(?P<last>[ -~]))?")


def _parse(rule: str) -> tuple[_Part, ...]:
    """Return the pattern of *rule*, which starts with a plus or a minus."""
    pattern = rule[2:]
    if pattern.endswith("/") and rule.startswith("-"):
        pattern += "**"
    anchored = pattern.startswith("/")
    tokens = [*_TOKEN.finditer(text := pattern.removeprefix("/"))]
    # A regular expression between two pairs of braces can be anything.
    if "{{" in text or sum(len(t[0]) for t in tokens) != len(text):
        raise UnreadableFiltersError(rule)
    in_a_folder = _Choice(((), (_Repeated(_ANY), _literal("/"))))
    try:
        parts = _parse_options(iter(tokens), in_braces=False).options[0]
    except ValueError as e:
        raise UnreadableFiltersError(rule) from e
    return parts if anchored else (in_a_folder, *parts)


def _parse_options(tokens: Iterator[re.Match[str]], *, in_braces: bool) -> _Choice:
    """Read *tokens* up to the brace that closes them, as what commas separate."""
    options: list[tuple[_Part, ...]] = [()]
    for token in tokens:
        match token["special"]:
            case "}" if in_braces:
                return _Choice(tuple(options))
            case "," if in_braces:
                options.append(())
            case "}":
                raise ValueError(token[0])
            case "{":
                options[-1] += (_parse_options(tokens, in_braces=True),)
            case _:
                options[-1] += (_parse_token(token),)
    if in_braces:
        open_brace = "{"
        raise ValueError(open_brace)
    return _Choice(tuple(options))


def _parse_token(token: re.Match[str]) -> _Part:
    if token["stars"] is not None:
        return _Repeated(_ANY if token["stars"] == "**" else _ANY_IN_NAME)
    elif token["listed"] is not None:
        return _Characters(frozenset(_listed(token["listed"])))
    elif token["special"] == "?":
        return _ANY_IN_NAME
    else:
        return _literal(token["escaped"] or token[0])


def _literal(character: str) -> _Characters:
    return _Characters(frozenset(character))


def _listed(text: str) -> Iterator[str]:
    """Return the characters that *text*, from between brackets, stands for."""
    ranges = [*_LISTED.finditer(text)]
    if sum(len(r[0]) for r in ranges) != len(text):
        raise ValueError(text)
    for found in ranges:
        first, last = found["first"], found["last"] or found["first"]
        if last < first:
            raise ValueError(text)
        yield from map(chr, range(ord(first), ord(last) + 1))


# Which texts to try: those that the patterns tell apart, and no others.

# They stand for what no pattern names: a letter with an accent, as one character or
# as a letter and its mark, and a character that is neither.
_ACCENTED, _MARK, _OTHER = "\ue000", "\ue001", "\ue002"
_SHOWN = str.maketrans({_ACCENTED: "é", _MARK: "\u0301", _OTHER: "·"})

_LETTERS = string.ascii_letters
# The first ones appear in the example.
_ASCII = (*_LETTERS, *string.digits, *string.punctuation, " ")


def _shown(path: str) -> str:
    return path.translate(_SHOWN)


def _same_texts(
    used: Sequence[frozenset[_Characters]],
) -> tuple[tuple[str, str], ...]:
    """
    Return the pairs of texts to add to two paths that stay the same file.

    Those that *used*, a set for each list of rules, does not tell apart are there once.
    """
    named = {c for characters in used for taken in characters for c in taken.listed}
    texts = _texts(frozenset(c for c in named if not c.isascii()))
    by_file: Mapping[str, list[str]] = {
        file: [text for text in texts if file in _files_of(text)]
        for file in dict.fromkeys(file for text in texts for file in _files_of(text))
    }
    alike = _alike(frozenset().union(*used))
    pairs = [pair for same in by_file.values() for pair in product(same, same)]
    # The first of those that are alike, for the example to be one that people write.
    first = {(alike(p[0]), alike(p[1])): p for p in reversed(pairs)}
    return tuple(p for p in pairs if first[alike(p[0]), alike(p[1])] is p)


def _alike(used: frozenset[_Characters]) -> Callable[[str], tuple[object, ...]]:
    """Return what gives the same key to texts that no pattern tells apart."""
    ordered = tuple(used)

    @cache
    def of_character(character: str) -> tuple[object, ...]:
        # A path cannot have every slash and dot.
        own = character if character in "/." else ""
        return (own, *(taken.has(character) for taken in ordered))

    return lambda text: tuple(map(of_character, text))


def _texts(named: frozenset[str]) -> tuple[str, ...]:
    """Return each character that can matter, and each letter with a mark."""
    marks = [c for c in sorted(named) if combining(c)]
    composed = {normalize("NFC", a + mark) for a in _LETTERS for mark in marks}
    others = {
        text
        for character in named | composed
        for cased in (character, character.lower(), character.upper())
        for form in ("NFC", "NFD")
        for text in (cased, normalize(form, cased), *normalize(form, cased))
    }
    accented = (letter + mark for letter in _LETTERS for mark in (_MARK, *marks))
    return tuple(
        dict.fromkeys(
            (*_ASCII, *sorted(others), _ACCENTED, _OTHER, _MARK, *accented),
        ),
    )


def _files_of(text: str) -> tuple[str, ...]:
    """Return what *text* is on a storage that ignores case and encodings."""
    return (
        tuple(letter + _MARK for letter in string.ascii_lowercase)
        if text == _ACCENTED
        else (normalize("NFD", text.lower()),)
    )
