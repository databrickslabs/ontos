"""The policies that NOTIFY a Notification Recipient by name (#1538).

A policy names a recipient in one of two ways, both resolved at run time:
``NOTIFY recipient:'<name>'`` (or ``recipient:<name>``), and a quoted NOTIFY list
where a comma-separated part is ``recipient:<name>``, e.g. ``NOTIFY 'self, recipient:<name>'``.
The reference is text in the rule, so deleting or renaming a recipient has to find
and rewrite it.

The rule is read as the DSL lexer (``compliance_dsl.Lexer``) reads it: a ``#``
comment and the text inside any other string are no references, a string may span
lines, and its ``\\`` escapes are decoded (a name may hold a backslash). Names can't
contain quotes or commas (``notification_recipients_manager``), so a list part is
exact. Every rewritten rule is parsed again before it is saved.
"""
from dataclasses import dataclass
from typing import Iterator, List, Optional, Tuple

from src.common.compliance_dsl import parse_rule

_RECIPIENT_PREFIX = 'recipient:'
_ESCAPES = {'n': '\n', 't': '\t', '\\': '\\'}


@dataclass(frozen=True)
class _Token:
    kind: str  # 'word', 'number', 'string' or 'punct'
    value: str  # a string's decoded value
    start: int
    end: int
    quote: str = ''


def _tokens(rule: str) -> List[_Token]:
    """The rule's words, strings and punctuation, as ``compliance_dsl.Lexer`` splits them.

    An unterminated string ends the scan (the parser refuses such a rule anyway).
    """
    tokens: List[_Token] = []
    i, n = 0, len(rule)
    while i < n:
        char = rule[i]
        if char in ' \t\r\n':
            i += 1
        elif char == '#':
            newline = rule.find('\n', i)
            i = n if newline < 0 else newline
        elif char in '\'"':
            start, i, value = i, i + 1, []
            while True:
                if i >= n:
                    return tokens
                c = rule[i]
                if c == char:
                    i += 1
                    break
                if c == '\\':
                    escaped = rule[i + 1] if i + 1 < n else ''
                    value.append(char if escaped == char else _ESCAPES.get(escaped, escaped))
                    i += 2
                else:
                    value.append(c)
                    i += 1
            tokens.append(_Token('string', ''.join(value), start, i, char))
        elif char.isdigit():
            # A number, as ``Lexer.read_number`` reads it (digits and one '.')
            start, dot = i, False
            while i < n and (rule[i].isdigit() or (rule[i] == '.' and not dot)):
                dot = dot or rule[i] == '.'
                i += 1
            tokens.append(_Token('number', rule[start:i], start, i))
        elif char.isalpha() or char == '_':
            start = i
            while i < n and (rule[i].isalnum() or rule[i] == '_'):
                i += 1
            tokens.append(_Token('word', rule[start:i], start, i))
        else:
            tokens.append(_Token('punct', char, i, i + 1))
            i += 1
    return tokens


def _quoted(value: str, quote: str = "'") -> str:
    """``value`` as a DSL string literal (its backslashes and quotes escaped)."""
    return quote + value.replace('\\', '\\\\').replace(quote, '\\' + quote) + quote


@dataclass(frozen=True)
class _Notify:
    """A NOTIFY action's recipients token: a reference's name, or a quoted list."""
    token: _Token
    is_reference: bool


def _notify_targets(rule: str) -> Iterator[_Notify]:
    tokens = _tokens(rule or '')
    for index, token in enumerate(tokens):
        if token.kind != 'word' or token.value.upper() != 'NOTIFY':
            continue
        following = tokens[index + 1:index + 4]
        if (
            len(following) == 3
            and following[0].kind == 'word' and following[0].value.lower() == 'recipient'
            and following[1].kind == 'punct' and following[1].value == ':'
            and following[2].kind in ('word', 'string')
        ):
            yield _Notify(following[2], True)
        elif following and following[0].kind == 'string':
            yield _Notify(following[0], False)


def _list_names(body: str) -> List[str]:
    names = []
    for part in body.split(','):
        part = part.strip()
        if part.lower().startswith(_RECIPIENT_PREFIX):
            names.append(part[len(_RECIPIENT_PREFIX):].strip())
    return names


def referenced_names(rule: str) -> List[str]:
    """The recipient names the rule's NOTIFY actions reference, in order."""
    names: List[str] = []
    for target in _notify_targets(rule):
        names.extend(_list_names(_list_of(target)))
    return names


def _list_of(target: _Notify) -> str:
    """The target's recipients as the runtime reads them: a comma-separated list.

    ``recipient:'a, recipient:b'`` parses as ``recipient:a, recipient:b``, which
    the runtime splits on commas like a quoted list.
    """
    value = target.token.value
    return f'{_RECIPIENT_PREFIX}{value}' if target.is_reference else value


def references(rule: str, name: str) -> bool:
    """Whether the rule references the recipient ``name`` (names compare without case)."""
    wanted = name.strip().lower()
    return any(found.lower() == wanted for found in referenced_names(rule))


def _renamed_list(body: str, wanted: str, new: str) -> Tuple[Optional[str], int]:
    parts = body.split(',')
    count = 0
    for index, part in enumerate(parts):
        stripped = part.strip()
        if stripped.lower().startswith(_RECIPIENT_PREFIX) and stripped[len(_RECIPIENT_PREFIX):].strip().lower() == wanted:
            lead = part[:len(part) - len(part.lstrip())]
            trail = part[len(part.rstrip()):]
            parts[index] = f"{lead}{_RECIPIENT_PREFIX}{new}{trail}"
            count += 1
    return (','.join(parts) if count else None), count


def rename_references(rule: str, old: str, new: str) -> Tuple[str, int]:
    """The rule with its references to ``old`` rewritten to ``new``, and how many changed.

    The rewritten rule must still parse, and name the same number of references
    (the caller saves nothing when it doesn't).
    """
    rule = rule or ''
    wanted = old.strip().lower()
    edits: List[Tuple[int, int, str]] = []
    count = 0
    for target in _notify_targets(rule):
        token = target.token
        body, changed = _renamed_list(_list_of(target), wanted, new)
        if not changed:
            continue
        if target.is_reference:
            # Every part of the list starts with the prefix the reference adds
            edits.append((token.start, token.end, _quoted(body[len(_RECIPIENT_PREFIX):])))
        else:
            edits.append((token.start, token.end, _quoted(body, token.quote)))
        count += changed
    rewritten = rule
    for start, end, text in sorted(edits, reverse=True):
        rewritten = rewritten[:start] + text + rewritten[end:]
    if count:
        parse_rule(rewritten)
        if len(referenced_names(rewritten)) != len(referenced_names(rule)):
            raise ValueError('rewriting the recipient changed the number of references')
    return rewritten, count
