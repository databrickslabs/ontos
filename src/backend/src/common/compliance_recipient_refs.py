"""The policies that NOTIFY a Notification Recipient by name (#1538).

A policy names a recipient as ``NOTIFY recipient:'<name>'`` (or ``recipient:<name>``).
The reference is text in the rule, so deleting or renaming a recipient has to find
and rewrite it. Names can't contain quotes or commas (``notification_recipients_manager``),
so the quoted form is exact. Every rewritten rule is parsed again before it is saved.
"""
import re

from src.common.compliance_dsl import parse_rule

_NOTIFY_RECIPIENT = re.compile(
    r"""(?P<head>\bNOTIFY\s+recipient\s*:\s*)"""
    r"""(?:'(?P<single>[^'\\\n]*)'|"(?P<double>[^"\\\n]*)"|(?P<ident>[A-Za-z_]\w*))""",
    re.IGNORECASE,
)


def _name(match: "re.Match[str]") -> str:
    for group in ('single', 'double', 'ident'):
        if match.group(group) is not None:
            return match.group(group).strip()
    return ''


def referenced_names(rule: str) -> list[str]:
    """The recipient names the rule's NOTIFY actions reference, in order."""
    return [_name(m) for m in _NOTIFY_RECIPIENT.finditer(rule or '')]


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

    def _replace(match: "re.Match[str]") -> str:
        nonlocal count
        if _name(match).lower() != wanted:
            return match.group(0)
        count += 1
        return f"{match.group('head')}'{new}'"

    rewritten = _NOTIFY_RECIPIENT.sub(_replace, rule or '')
    if count:
        parse_rule(rewritten)
        if len(referenced_names(rewritten)) != len(referenced_names(rule)):
            raise ValueError('rewriting the recipient changed the number of references')
    return rewritten, count
