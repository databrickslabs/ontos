"""The policies that NOTIFY a Notification Recipient by name (#1538).

A policy names a recipient in one of two ways, both resolved at run time:
``NOTIFY recipient:'<name>'`` (or ``recipient:<name>``), and a quoted NOTIFY list
where a comma-separated part is ``recipient:<name>``, e.g. ``NOTIFY 'self, recipient:<name>'``.
The reference is text in the rule, so deleting or renaming a recipient has to find
and rewrite it. Names can't contain quotes or commas (``notification_recipients_manager``),
so the quoted form is exact. Every rewritten rule is parsed again before it is saved.
"""
import re

from src.common.compliance_dsl import parse_rule

_RECIPIENT_PREFIX = 'recipient:'

# NOTIFY recipient:'name' / NOTIFY recipient:name
_NOTIFY_REFERENCE = re.compile(
    r"""(?P<head>\bNOTIFY\s+recipient\s*:\s*)"""
    r"""(?:'(?P<single>[^'\\\n]*)'|"(?P<double>[^"\\\n]*)"|(?P<ident>[A-Za-z_]\w*))""",
    re.IGNORECASE,
)
# NOTIFY 'a, recipient:name, b' (a comma-separated list; each part is a target)
_NOTIFY_LIST = re.compile(r"""(?P<head>\bNOTIFY\s+)(?P<quote>['"])(?P<body>[^'"\\\n]*)(?P=quote)""", re.IGNORECASE)


def _reference_name(match: "re.Match[str]") -> str:
    for group in ('single', 'double', 'ident'):
        if match.group(group) is not None:
            return match.group(group).strip()
    return ''


def _list_names(body: str) -> list[str]:
    names = []
    for part in body.split(','):
        part = part.strip()
        if part.lower().startswith(_RECIPIENT_PREFIX):
            names.append(part[len(_RECIPIENT_PREFIX):].strip())
    return names


def referenced_names(rule: str) -> list[str]:
    """The recipient names the rule's NOTIFY actions reference, in order."""
    names = [_reference_name(m) for m in _NOTIFY_REFERENCE.finditer(rule or '')]
    for m in _NOTIFY_LIST.finditer(rule or ''):
        names.extend(_list_names(m.group('body')))
    return names


def references(rule: str, name: str) -> bool:
    """Whether the rule references the recipient ``name`` (names compare without case)."""
    wanted = name.strip().lower()
    return any(found.lower() == wanted for found in referenced_names(rule))


def rename_references(rule: str, old: str, new: str) -> tuple[str, int]:
    """The rule with its references to ``old`` rewritten to ``new``, and how many changed.

    The rewritten rule must still parse, and name the same number of references
    (the caller saves nothing when it doesn't).
    """
    wanted = old.strip().lower()
    count = 0

    def _replace_reference(match: "re.Match[str]") -> str:
        nonlocal count
        if _reference_name(match).lower() != wanted:
            return match.group(0)
        count += 1
        return f"{match.group('head')}'{new}'"

    def _replace_list(match: "re.Match[str]") -> str:
        nonlocal count
        parts = match.group('body').split(',')
        changed = False
        for index, part in enumerate(parts):
            stripped = part.strip()
            if stripped.lower().startswith(_RECIPIENT_PREFIX) and stripped[len(_RECIPIENT_PREFIX):].strip().lower() == wanted:
                lead = part[:len(part) - len(part.lstrip())]
                parts[index] = f"{lead}{_RECIPIENT_PREFIX}{new}"
                count += 1
                changed = True
        if not changed:
            return match.group(0)
        quote = match.group('quote')
        return f"{match.group('head')}{quote}{','.join(parts)}{quote}"

    rewritten = _NOTIFY_REFERENCE.sub(_replace_reference, rule or '')
    rewritten = _NOTIFY_LIST.sub(_replace_list, rewritten)
    if count:
        parse_rule(rewritten)
        if len(referenced_names(rewritten)) != len(referenced_names(rule)):
            raise ValueError('rewriting the recipient changed the number of references')
    return rewritten, count
