"""Compliance DSL Parser and Evaluator.

This module provides a Domain-Specific Language (DSL) for defining compliance rules
that can be evaluated against various entities (catalogs, schemas, tables, data products, etc.).

Syntax Overview:
    MATCH (entity:Type)
    WHERE entity.property OP value [AND/OR ...]
    ASSERT condition
    ON_PASS action
    ON_FAIL action

Supported Operators:
    =, !=, >, <, >=, <=, MATCHES (regex), IN, CONTAINS, HAS_TAG, TAG

Functions:
    HAS_TAG, TAG, LENGTH, UPPER, LOWER,
    COLUMNS_WITHOUT_TAG_COUNT('<key>'), TAGGED_COLUMN_COUNT('<key>') (the columns
    of a Unity Catalog table without / with the governed tag ``key``),
    LLM_CHECK(<text>, '<criterion>') (the serving endpoint's verdict on the text;
    see compliance_llm_check)

Actions:
    PASS
    FAIL <message>
    ASSIGN_TAG <key>: <value>
    REMOVE_TAG <key>
    NOTIFY <recipients>          e.g. NOTIFY 'self, entity_owner' or NOTIFY recipient:'Data Stewards'

Example:
    MATCH (obj:Object)
    WHERE obj.type IN ['table', 'view']
    ASSERT obj.name MATCHES '^[a-z][a-z0-9_]*$'
    ON_FAIL FAIL 'Name must be lowercase with underscores'
"""

from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, NamedTuple, Optional, Tuple, Union
import re

from src.common.api_errors import CodedValueError
from src.common.logging import get_logger

logger = get_logger(__name__)


class TokenType(Enum):
    """Token types for DSL lexer."""
    # Keywords
    MATCH = "MATCH"
    WHERE = "WHERE"
    ASSERT = "ASSERT"
    ON_PASS = "ON_PASS"
    ON_FAIL = "ON_FAIL"
    CASE = "CASE"
    WHEN = "WHEN"
    THEN = "THEN"
    ELSE = "ELSE"
    END = "END"

    # Operators
    EQ = "="
    NEQ = "!="
    GT = ">"
    LT = "<"
    GTE = ">="
    LTE = "<="
    MATCHES = "MATCHES"
    IN = "IN"
    CONTAINS = "CONTAINS"
    AND = "AND"
    OR = "OR"
    NOT = "NOT"

    # Functions
    HAS_TAG = "HAS_TAG"
    TAG = "TAG"
    HAS_CONCEPT = "HAS_CONCEPT"
    LENGTH = "LENGTH"
    UPPER = "UPPER"
    LOWER = "LOWER"
    LLM_CHECK = "LLM_CHECK"
    COLUMNS_WITHOUT_TAG_COUNT = "COLUMNS_WITHOUT_TAG_COUNT"
    TAGGED_COLUMN_COUNT = "TAGGED_COLUMN_COUNT"

    # Actions
    PASS = "PASS"
    FAIL = "FAIL"
    ASSIGN_TAG = "ASSIGN_TAG"
    REMOVE_TAG = "REMOVE_TAG"
    NOTIFY = "NOTIFY"

    # Literals and identifiers
    IDENTIFIER = "IDENTIFIER"
    STRING = "STRING"
    NUMBER = "NUMBER"
    TRUE = "TRUE"
    FALSE = "FALSE"

    # Punctuation
    LPAREN = "("
    RPAREN = ")"
    LBRACKET = "["
    RBRACKET = "]"
    COMMA = ","
    COLON = ":"
    DOT = "."

    # Special
    EOF = "EOF"
    NEWLINE = "NEWLINE"


@dataclass
class Token:
    """Token representation."""
    type: TokenType
    value: Any
    line: int
    column: int


# Tokens that end a value: a '-' after one of these is not a negative literal.
_VALUE_END_TOKENS = frozenset({
    TokenType.IDENTIFIER, TokenType.STRING, TokenType.NUMBER, TokenType.TRUE,
    TokenType.FALSE, TokenType.RPAREN, TokenType.RBRACKET,
})


class Lexer:
    """Tokenize DSL input."""

    KEYWORDS = {
        'MATCH', 'WHERE', 'ASSERT', 'ON_PASS', 'ON_FAIL',
        'CASE', 'WHEN', 'THEN', 'ELSE', 'END',
        'MATCHES', 'IN', 'CONTAINS', 'AND', 'OR', 'NOT',
        'HAS_TAG', 'TAG', 'HAS_CONCEPT', 'LENGTH', 'UPPER', 'LOWER', 'LLM_CHECK',
        'COLUMNS_WITHOUT_TAG_COUNT', 'TAGGED_COLUMN_COUNT',
        'PASS', 'FAIL', 'ASSIGN_TAG', 'REMOVE_TAG', 'NOTIFY',
        'TRUE', 'FALSE'
    }

    def __init__(self, text: str):
        self.text = text
        self.pos = 0
        self.line = 1
        self.column = 1

    def error(self, msg: str) -> Exception:
        return ValueError(f"Lexer error at line {self.line}, column {self.column}: {msg}")

    def peek(self, offset: int = 0) -> Optional[str]:
        """Look ahead at character without consuming."""
        pos = self.pos + offset
        return self.text[pos] if pos < len(self.text) else None

    def advance(self) -> Optional[str]:
        """Consume and return current character."""
        if self.pos >= len(self.text):
            return None
        char = self.text[self.pos]
        self.pos += 1
        if char == '\n':
            self.line += 1
            self.column = 1
        else:
            self.column += 1
        return char

    def skip_whitespace(self):
        """Skip whitespace except newlines."""
        while self.peek() and self.peek() in ' \t\r':
            self.advance()

    def read_string(self, quote: str) -> str:
        """Read a quoted string."""
        value = []
        self.advance()  # consume opening quote
        while True:
            char = self.peek()
            if char is None:
                raise self.error("Unterminated string")
            if char == quote:
                self.advance()  # consume closing quote
                break
            if char == '\\':
                self.advance()
                escaped = self.advance()
                if escaped == 'n':
                    value.append('\n')
                elif escaped == 't':
                    value.append('\t')
                elif escaped == '\\':
                    value.append('\\')
                elif escaped == quote:
                    value.append(quote)
                else:
                    value.append(escaped or '')
            else:
                value.append(char)
                self.advance()
        return ''.join(value)

    def read_number(self) -> Union[int, float]:
        """Read a number."""
        value = []
        has_dot = False
        while self.peek() and (self.peek().isdigit() or self.peek() == '.'):
            char = self.peek()
            if char == '.':
                if has_dot:
                    break
                has_dot = True
            value.append(char)
            self.advance()
        num_str = ''.join(value)
        return float(num_str) if has_dot else int(num_str)

    def read_identifier(self) -> str:
        """Read an identifier or keyword."""
        value = []
        while self.peek() and (self.peek().isalnum() or self.peek() == '_'):
            value.append(self.peek())
            self.advance()
        return ''.join(value)

    def tokenize(self) -> List[Token]:
        """Tokenize the entire input."""
        tokens = []

        while self.pos < len(self.text):
            self.skip_whitespace()

            if self.pos >= len(self.text):
                break

            line, column = self.line, self.column
            char = self.peek()

            # Newlines
            if char == '\n':
                self.advance()
                continue

            # Comments
            if char == '#':
                while self.peek() and self.peek() != '\n':
                    self.advance()
                continue

            # Strings
            if char in '"\'':
                quote = char
                value = self.read_string(quote)
                tokens.append(Token(TokenType.STRING, value, line, column))
                continue

            # Numbers (a '-' right before a digit is a negative literal where a
            # value can start: at the beginning, after an operator, '(' '[' or ',')
            if char.isdigit() or (
                char == '-' and (self.peek(1) or '').isdigit()
                and (not tokens or tokens[-1].type not in _VALUE_END_TOKENS)
            ):
                negative = char == '-'
                if negative:
                    self.advance()
                value = self.read_number()
                tokens.append(Token(TokenType.NUMBER, -value if negative else value, line, column))
                continue

            # Identifiers and keywords
            if char.isalpha() or char == '_':
                value = self.read_identifier()
                value_upper = value.upper()
                if value_upper in self.KEYWORDS:
                    tokens.append(Token(TokenType[value_upper], value_upper, line, column))
                else:
                    tokens.append(Token(TokenType.IDENTIFIER, value, line, column))
                continue

            # Two-character operators
            if char == '!' and self.peek(1) == '=':
                self.advance()
                self.advance()
                tokens.append(Token(TokenType.NEQ, '!=', line, column))
                continue

            if char == '>' and self.peek(1) == '=':
                self.advance()
                self.advance()
                tokens.append(Token(TokenType.GTE, '>=', line, column))
                continue

            if char == '<' and self.peek(1) == '=':
                self.advance()
                self.advance()
                tokens.append(Token(TokenType.LTE, '<=', line, column))
                continue

            # Single-character operators
            single_char_tokens = {
                '=': TokenType.EQ,
                '>': TokenType.GT,
                '<': TokenType.LT,
                '(': TokenType.LPAREN,
                ')': TokenType.RPAREN,
                '[': TokenType.LBRACKET,
                ']': TokenType.RBRACKET,
                ',': TokenType.COMMA,
                ':': TokenType.COLON,
                '.': TokenType.DOT,
            }

            if char in single_char_tokens:
                self.advance()
                tokens.append(Token(single_char_tokens[char], char, line, column))
                continue

            raise self.error(f"Unexpected character: {char}")

        tokens.append(Token(TokenType.EOF, None, self.line, self.column))
        return tokens


class ASTNode:
    """Base class for AST nodes."""
    pass


@dataclass
class BinaryOp(ASTNode):
    """Binary operation node."""
    op: TokenType
    left: ASTNode
    right: ASTNode


@dataclass
class UnaryOp(ASTNode):
    """Unary operation node."""
    op: TokenType
    operand: ASTNode


@dataclass
class PropertyAccess(ASTNode):
    """Property access node (e.g., obj.name)."""
    object: str
    property: str


@dataclass
class FunctionCall(ASTNode):
    """Function call node."""
    name: str
    args: List[ASTNode]


@dataclass
class Literal(ASTNode):
    """Literal value node."""
    value: Any


@dataclass
class ListLiteral(ASTNode):
    """List literal node."""
    values: List[ASTNode]


@dataclass
class CaseExpression(ASTNode):
    """CASE WHEN expression node."""
    subject: Optional[ASTNode]
    when_clauses: List[Tuple[ASTNode, ASTNode]]  # (condition, result)
    else_clause: Optional[ASTNode]


class Parser:
    """Parse tokenized DSL input into AST."""

    def __init__(self, tokens: List[Token]):
        self.tokens = tokens
        self.pos = 0

    def error(self, msg: str) -> Exception:
        token = self.current()
        return ValueError(f"Parser error at line {token.line}, column {token.column}: {msg}")

    def current(self) -> Token:
        """Get current token."""
        return self.tokens[self.pos] if self.pos < len(self.tokens) else self.tokens[-1]

    def peek(self, offset: int = 1) -> Token:
        """Look ahead at token."""
        pos = self.pos + offset
        return self.tokens[pos] if pos < len(self.tokens) else self.tokens[-1]

    def advance(self) -> Token:
        """Consume and return current token."""
        token = self.current()
        if self.pos < len(self.tokens) - 1:
            self.pos += 1
        return token

    def expect(self, token_type: TokenType) -> Token:
        """Consume token of expected type or raise error."""
        token = self.current()
        if token.type != token_type:
            raise self.error(f"Expected {token_type.value}, got {token.type.value}")
        return self.advance()

    def parse_primary(self) -> ASTNode:
        """Parse primary expression."""
        token = self.current()

        # String literal
        if token.type == TokenType.STRING:
            self.advance()
            return Literal(token.value)

        # Number literal
        if token.type == TokenType.NUMBER:
            self.advance()
            return Literal(token.value)

        # Boolean literals (case-insensitive: True/False/true/false)
        if token.type == TokenType.TRUE:
            self.advance()
            return Literal(True)

        if token.type == TokenType.FALSE:
            self.advance()
            return Literal(False)

        # List literal
        if token.type == TokenType.LBRACKET:
            return self.parse_list()

        # Parenthesized expression
        if token.type == TokenType.LPAREN:
            self.advance()
            expr = self.parse_or_expression()
            self.expect(TokenType.RPAREN)
            return expr

        # CASE expression
        if token.type == TokenType.CASE:
            return self.parse_case_expression()

        # Function call
        if token.type in (TokenType.HAS_TAG, TokenType.TAG, TokenType.HAS_CONCEPT,
                          TokenType.LENGTH, TokenType.UPPER, TokenType.LOWER,
                          TokenType.LLM_CHECK, TokenType.COLUMNS_WITHOUT_TAG_COUNT,
                          TokenType.TAGGED_COLUMN_COUNT):
            return self.parse_function_call()

        # Property access or identifier
        if token.type == TokenType.IDENTIFIER:
            name = token.value
            self.advance()

            # Check for property access
            if self.current().type == TokenType.DOT:
                self.advance()
                prop = self.expect(TokenType.IDENTIFIER).value
                return PropertyAccess(name, prop)

            return Literal(name)

        raise self.error(f"Unexpected token: {token.type.value}")

    def parse_list(self) -> ListLiteral:
        """Parse list literal [a, b, c]."""
        self.expect(TokenType.LBRACKET)
        values = []

        while self.current().type != TokenType.RBRACKET:
            values.append(self.parse_primary())
            if self.current().type == TokenType.COMMA:
                self.advance()
            elif self.current().type != TokenType.RBRACKET:
                raise self.error("Expected ',' or ']' in list")

        self.expect(TokenType.RBRACKET)
        return ListLiteral(values)

    def parse_function_call(self) -> FunctionCall:
        """Parse function call."""
        name = self.advance().value
        self.expect(TokenType.LPAREN)

        args = []
        while self.current().type != TokenType.RPAREN:
            args.append(self.parse_or_expression())
            if self.current().type == TokenType.COMMA:
                self.advance()
            elif self.current().type != TokenType.RPAREN:
                raise self.error("Expected ',' or ')' in function call")

        self.expect(TokenType.RPAREN)
        return FunctionCall(name, args)

    def parse_case_expression(self) -> CaseExpression:
        """Parse CASE WHEN expression."""
        self.expect(TokenType.CASE)

        # Optional subject (for CASE subject WHEN ...)
        subject = None
        if self.current().type != TokenType.WHEN:
            subject = self.parse_primary()

        # WHEN clauses
        when_clauses = []
        while self.current().type == TokenType.WHEN:
            self.advance()
            condition = self.parse_or_expression()
            self.expect(TokenType.THEN)
            result = self.parse_or_expression()
            when_clauses.append((condition, result))

        # ELSE clause
        else_clause = None
        if self.current().type == TokenType.ELSE:
            self.advance()
            else_clause = self.parse_or_expression()

        self.expect(TokenType.END)
        return CaseExpression(subject, when_clauses, else_clause)

    def parse_comparison(self) -> ASTNode:
        """Parse comparison expression."""
        left = self.parse_primary()

        comp_ops = {
            TokenType.EQ, TokenType.NEQ, TokenType.GT, TokenType.LT,
            TokenType.GTE, TokenType.LTE, TokenType.MATCHES,
            TokenType.IN, TokenType.CONTAINS
        }

        if self.current().type in comp_ops:
            op = self.advance().type
            right = self.parse_primary()
            return BinaryOp(op, left, right)

        return left

    def parse_not_expression(self) -> ASTNode:
        """Parse NOT expression."""
        if self.current().type == TokenType.NOT:
            self.advance()
            return UnaryOp(TokenType.NOT, self.parse_comparison())
        return self.parse_comparison()

    def parse_and_expression(self) -> ASTNode:
        """Parse AND expression."""
        left = self.parse_not_expression()

        while self.current().type == TokenType.AND:
            self.advance()
            right = self.parse_not_expression()
            left = BinaryOp(TokenType.AND, left, right)

        return left

    def parse_or_expression(self) -> ASTNode:
        """Parse OR expression."""
        left = self.parse_and_expression()

        while self.current().type == TokenType.OR:
            self.advance()
            right = self.parse_and_expression()
            left = BinaryOp(TokenType.OR, left, right)

        return left

    def parse_expression(self) -> ASTNode:
        """Parse full expression."""
        return self.parse_or_expression()


# Property roots that read a nested namespace of the evaluated object.
NAMESPACE_ROOTS = ("ctx", "req", "policy_ref")
# Namespaces that never fall back to top-level keys: an object without the namespace
# (a data product, say) reads absent, not an unrelated top-level key of the same name.
CLOSED_NAMESPACE_ROOTS = ("policy_ref",)
# ARF strict evaluation only (#1294 slice 4): the resolve-time facts read as ``fact.<name>``.
# A regular Compliance rule has no such namespace: ``fact.x`` there reads the top-level ``x``.
STRICT_NAMESPACE_ROOTS = ("fact",)


class _Unknown:
    """The value of a strict-mode comparison whose operand is absent (three-valued logic).

    Only :func:`evaluate_rule_strict` reads it, through the Kleene connectives; it has no
    truth value of its own, so a stray ``bool()`` on it is an error, not a pass.
    """

    def __repr__(self) -> str:
        return "UNKNOWN"

    def __bool__(self) -> bool:
        raise TypeError("UNKNOWN has no truth value; strict evaluation resolves it")


UNKNOWN = _Unknown()


def llm_check_criterion(node: 'FunctionCall') -> Optional[str]:
    """The criterion of an LLM_CHECK call: its 2nd argument if a non-empty string literal."""
    if len(node.args) != 2:
        return None
    arg = node.args[1]
    if isinstance(arg, Literal) and isinstance(arg.value, str) and arg.value.strip():
        return arg.value.strip()
    return None


class LlmCheckCriterionError(CodedValueError):
    """An LLM_CHECK whose criterion isn't a string literal (rejected on save)."""

    code = 'llm_check_criterion_not_literal'


class Evaluator:
    """Evaluate AST against an object.

    ``strict`` (ARF only) reads an absent operand (None or "") as :data:`UNKNOWN` and
    combines it with Kleene logic (``UNKNOWN OR TRUE`` is TRUE, ``UNKNOWN AND FALSE``
    is FALSE, ``NOT UNKNOWN`` is UNKNOWN). The default keeps the general DSL semantics,
    where a missing value compares unequal (so ``NOT (x = y)`` holds for an absent ``x``).
    ``missing`` collects the ``(root, property)`` reads that were absent.

    ``llm_checker`` (a ``compliance_llm_check.LlmChecker``) evaluates
    ``LLM_CHECK``; without one, LLM_CHECK fails the rule with
    ``llm_check_not_available``. The outcome of every LLM_CHECK evaluated is
    kept in ``llm_checks``, in order.
    """

    def __init__(
        self, obj: Dict[str, Any], strict: bool = False,
        llm_checker: Optional[Any] = None,
    ):
        self.obj = obj
        self.strict = strict
        self.missing: List[Tuple[str, str]] = []
        self.llm_checker = llm_checker
        self.llm_checks: List[Any] = []

    def error(self, msg: str) -> Exception:
        return ValueError(f"Evaluation error: {msg}")

    def evaluate(self, node: ASTNode) -> Any:
        """Evaluate AST node."""
        if isinstance(node, Literal):
            return node.value

        if isinstance(node, ListLiteral):
            return [self.evaluate(v) for v in node.values]

        if isinstance(node, PropertyAccess):
            # ``ctx.x`` / ``req.x`` read a namespace when the object carries it
            # (Authority Relations: AR parameters / request context); any other
            # prefix (``obj.``, ``p.``…) reads the object's top-level key.
            roots = NAMESPACE_ROOTS + STRICT_NAMESPACE_ROOTS if self.strict else NAMESPACE_ROOTS
            closed = CLOSED_NAMESPACE_ROOTS + STRICT_NAMESPACE_ROOTS if self.strict else CLOSED_NAMESPACE_ROOTS
            scoped = self.obj.get(node.object) if node.object in roots else None
            if isinstance(scoped, dict):
                value = scoped.get(node.property)
            elif node.object in closed:
                value = None
            else:
                value = self.obj.get(node.property)
            if self.strict and (value is None or value == ""):
                self.missing.append((node.object, node.property))
                return UNKNOWN
            return value

        if isinstance(node, FunctionCall):
            return self.evaluate_function(node)

        if isinstance(node, UnaryOp):
            return self.evaluate_unary_op(node)

        if isinstance(node, BinaryOp):
            return self.evaluate_binary_op(node)

        if isinstance(node, CaseExpression):
            return self.evaluate_case(node)

        raise self.error(f"Unknown node type: {type(node)}")

    def evaluate_function(self, node: FunctionCall) -> Any:
        """Evaluate function call."""
        if self.strict and any(self.evaluate(a) is UNKNOWN for a in node.args):
            return UNKNOWN

        if node.name == 'HAS_TAG':
            if len(node.args) != 1:
                raise self.error("HAS_TAG expects 1 argument")
            key = self.evaluate(node.args[0])
            tags = self.obj.get('tags', {})
            return key in tags

        if node.name == 'TAG':
            if len(node.args) != 1:
                raise self.error("TAG expects 1 argument")
            key = self.evaluate(node.args[0])
            tags = self.obj.get('tags', {})
            return tags.get(key)

        if node.name == 'HAS_CONCEPT':
            # The entity's semantic links (``concepts``): matched by IRI or by label
            if len(node.args) != 1:
                raise self.error("HAS_CONCEPT expects 1 argument")
            key = self.evaluate(node.args[0])
            if key is None:
                return False
            return any(key in (c.get('iri'), c.get('label')) for c in self.obj.get('concepts') or [])

        if node.name == 'LENGTH':
            if len(node.args) != 1:
                raise self.error("LENGTH expects 1 argument")
            value = self.evaluate(node.args[0])
            return len(value) if value else 0

        if node.name == 'UPPER':
            if len(node.args) != 1:
                raise self.error("UPPER expects 1 argument")
            value = self.evaluate(node.args[0])
            return str(value).upper() if value else ''

        if node.name == 'LOWER':
            if len(node.args) != 1:
                raise self.error("LOWER expects 1 argument")
            value = self.evaluate(node.args[0])
            return str(value).lower() if value else ''

        if node.name == 'LLM_CHECK':
            return self.evaluate_llm_check(node)

        if node.name in ('COLUMNS_WITHOUT_TAG_COUNT', 'TAGGED_COLUMN_COUNT'):
            return self.evaluate_column_tag_count(node)

        raise self.error(f"Unknown function: {node.name}")

    def evaluate_column_tag_count(self, node: FunctionCall) -> int:
        """How many columns of the table have (TAGGED_COLUMN_COUNT) or lack
        (COLUMNS_WITHOUT_TAG_COUNT) the governed tag ``key``.

        Reads ``column_tags`` (``{column: {tag: value}}``). Where it wasn't read
        (not a UC table, or an asset's maturity gate), the call is an evaluation
        error, so the rule fails under any operator (``!=``, ``NOT``) instead of
        passing on tags nobody read.
        """
        if len(node.args) != 1:
            raise self.error(f"{node.name} expects 1 argument: a tag key")
        key = self.evaluate(node.args[0])
        if not isinstance(key, str):
            raise self.error(f"{node.name} expects a tag key as a string")
        column_tags = self.obj.get('column_tags')
        if not isinstance(column_tags, dict):
            raise self.error(
                f"{node.name} needs the column tags of a Unity Catalog table, "
                f"which weren't read for this object"
            )
        tagged = sum(1 for tags in column_tags.values() if key in (tags or {}))
        return tagged if node.name == 'TAGGED_COLUMN_COUNT' else len(column_tags) - tagged

    def evaluate_llm_check(self, node: FunctionCall) -> bool:
        """LLM_CHECK(<text>, '<criterion>'): the model's verdict on the text.

        A check without a verdict raises ``LlmCheckError``, so the rule fails
        whatever the expression around it is (``NOT LLM_CHECK(...)`` too).
        """
        from src.common.compliance_llm_check import (
            NOT_AVAILABLE, LlmCheckError, LlmCheckResult,
        )

        if len(node.args) != 2:
            raise self.error("LLM_CHECK expects 2 arguments: a text and a criterion")
        criterion = llm_check_criterion(node)
        if criterion is None:
            # Only the rule author writes the criterion: it goes in the system
            # prompt, so it can't come from entity data (an expression)
            raise self.error("LLM_CHECK expects the criterion as a non-empty string literal")
        text = self.evaluate(node.args[0])
        try:
            if self.llm_checker is None:
                raise LlmCheckError(LlmCheckResult(criterion, False, code=NOT_AVAILABLE))
            result = self.llm_checker.check(text, criterion)
        except LlmCheckError as e:
            self.llm_checks.append(e.result)
            raise
        self.llm_checks.append(result)
        return result.passed

    def evaluate_unary_op(self, node: UnaryOp) -> Any:
        """Evaluate unary operation."""
        if node.op == TokenType.NOT:
            value = self.evaluate(node.operand)
            if self.strict:
                return UNKNOWN if value is UNKNOWN else not value
            return not value
        raise self.error(f"Unknown unary operator: {node.op}")

    def evaluate_binary_op(self, node: BinaryOp) -> Any:
        """Evaluate binary operation."""
        op = node.op

        # Boolean operators
        if op in (TokenType.AND, TokenType.OR) and self.strict:
            return self._kleene(op, node)
        if op == TokenType.AND:
            return self.evaluate(node.left) and self.evaluate(node.right)
        if op == TokenType.OR:
            return self.evaluate(node.left) or self.evaluate(node.right)

        # Comparison operators
        left = self.evaluate(node.left)
        right = self.evaluate(node.right)
        if self.strict and (left is UNKNOWN or right is UNKNOWN):
            return UNKNOWN

        if self.strict and op in (TokenType.EQ, TokenType.NEQ):
            same = _same_value(left, right)
            return same if op == TokenType.EQ else not same
        if op in (TokenType.EQ, TokenType.NEQ):
            # Python considers bool a subclass of int, but DSL booleans must not
            # compare equal to numeric entity values such as 1 or 0.
            has_bool_number_mismatch = (
                (type(left) is bool and type(right) in (int, float))
                or (type(right) is bool and type(left) in (int, float))
            )
            # Bool-to-bool intentionally falls through because neither type is int or float.
            if has_bool_number_mismatch:
                return op == TokenType.NEQ
            return left == right if op == TokenType.EQ else left != right
        if op == TokenType.GT:
            return left > right if left is not None and right is not None else False
        if op == TokenType.LT:
            return left < right if left is not None and right is not None else False
        if op == TokenType.GTE:
            return left >= right if left is not None and right is not None else False
        if op == TokenType.LTE:
            return left <= right if left is not None and right is not None else False

        if op == TokenType.MATCHES:
            if left is None:
                return False
            pattern = str(right)
            return re.match(pattern, str(left)) is not None

        if op == TokenType.IN:
            if not isinstance(right, list):
                raise self.error("IN operator requires list on right side")
            if self.strict:
                return any(_same_value(left, item) for item in right)
            return left in right

        if op == TokenType.CONTAINS:
            if left is None:
                return False
            if isinstance(left, (list, dict)):
                return right in left
            return str(right) in str(left)

        raise self.error(f"Unknown binary operator: {op}")

    def _kleene(self, op: TokenType, node: BinaryOp) -> Any:
        """AND / OR over True, False and UNKNOWN. Both sides are read, so every absent operand is recorded."""
        left = self._truth(self.evaluate(node.left))
        right = self._truth(self.evaluate(node.right))
        if op == TokenType.AND:
            if left is False or right is False:
                return False
            return UNKNOWN if UNKNOWN in (left, right) else True
        if left is True or right is True:
            return True
        return UNKNOWN if UNKNOWN in (left, right) else False

    @staticmethod
    def _truth(value: Any) -> Any:
        return UNKNOWN if value is UNKNOWN else bool(value)

    def evaluate_case(self, node: CaseExpression) -> Any:
        """Evaluate CASE expression."""
        if self.strict:
            return self._case_strict(node)
        subject_value = self.evaluate(node.subject) if node.subject else None

        for condition, result in node.when_clauses:
            # If subject exists, compare it to condition
            if node.subject:
                if subject_value == self.evaluate(condition):
                    return self.evaluate(result)
            # Otherwise, evaluate condition as boolean
            else:
                if self.evaluate(condition):
                    return self.evaluate(result)

        # ELSE clause
        if node.else_clause:
            return self.evaluate(node.else_clause)

        return None

    def _case_strict(self, node: CaseExpression) -> Any:
        """CASE under strict evaluation: an UNKNOWN subject or condition makes the CASE UNKNOWN."""
        subject_value = self.evaluate(node.subject) if node.subject else None
        if subject_value is UNKNOWN:
            return UNKNOWN
        for condition, result in node.when_clauses:
            cond = self.evaluate(condition)
            if cond is UNKNOWN:
                return UNKNOWN
            if (subject_value == cond) if node.subject else bool(cond):
                return self.evaluate(result)
        if node.else_clause:
            return self.evaluate(node.else_clause)
        return None


class RuleOutcome(NamedTuple):
    """An ASSERT evaluated under ARF strict semantics.

    ``passed`` is None when the rule is undecidable because an operand is absent;
    ``missing`` lists the absent ``(root, property)`` reads; ``message`` is the failure
    text for a rule that evaluated to False (or an evaluation error).
    """

    passed: Optional[bool]
    missing: Tuple[Tuple[str, str], ...]
    message: Optional[str]


_NUMERIC_TEXT_RE = re.compile(r"^\s*-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\s*$")


def _same_value(a: Any, b: Any) -> bool:
    """Equality under strict (ARF) evaluation: a number equals its text form.

    ARF reads a numeric-looking request value as a number but keeps identity fields
    (``object_id``, ``actor_identity``, ``action``) as text, and a parameter may be
    stored either way. ``'1234'`` and ``1234`` are therefore the same value, so a
    deny-list holds whichever form each side has (#1491 review). A boolean never
    equals a number.
    """
    if (type(a) is bool) != (type(b) is bool) and any(type(x) in (int, float) for x in (a, b)):
        return False
    if a == b:
        return True
    for num, text in ((a, b), (b, a)):
        if type(num) in (int, float) and isinstance(text, str) and _NUMERIC_TEXT_RE.match(text):
            return float(text) == float(num)
    return False


def _parse_assert(rule: str) -> Tuple[str, ASTNode]:
    assert_part = rule.split('ASSERT', 1)[1].strip()
    tokens = Lexer(assert_part).tokenize()
    return assert_part, Parser(tokens).parse_expression()


def parse_assert_expression(rule: str) -> ASTNode:
    """The ASSERT expression of a rule, parsed as :func:`evaluate_rule_on_object` parses it.

    Raises on a rule without ASSERT or one that doesn't parse.
    """
    return _parse_assert(rule)[1]


def evaluate_rule_on_object(
    rule: str, obj: Dict[str, Any], *, strict: bool = False,
) -> Tuple[bool, Optional[str]]:
    """Evaluate a Compliance DSL rule against a single object.

    Args:
        rule: DSL rule string
        obj: Object to evaluate against
        strict: Fail a rule with input after its last clause (``parse_rule``
            with ``strict``) instead of evaluating only the leading expression

    Returns:
        Tuple of (passed, error_message)
        - passed: True if rule passed, False otherwise
        - error_message: Error message if failed, None if passed

    Example:
        >>> rule = "ASSERT obj.name MATCHES '^[a-z][a-z0-9_]*$'"
        >>> obj = {"name": "valid_table"}
        >>> evaluate_rule_on_object(rule, obj)
        (True, None)
    """
    try:
        # Extract ASSERT clause
        if 'ASSERT' not in rule:
            return False, "Rule must contain ASSERT clause"
        if strict:
            parse_rule(rule, strict=True)

        assert_part, ast = _parse_assert(rule)

        # Evaluate
        result = Evaluator(obj).evaluate(ast)

        # Convert to boolean
        passed = bool(result)

        if passed:
            return True, None
        else:
            # Generate helpful error message
            return False, f"Assertion failed: {assert_part}"

    except Exception as e:
        return False, f"DSL evaluation error: {str(e)}"


def evaluate_rule_strict(rule: str, obj: Dict[str, Any]) -> RuleOutcome:
    """Evaluate an ASSERT with ARF strict semantics (three-valued, see :class:`Evaluator`).

    A comparison on an absent operand is UNKNOWN; the connectives combine it with
    Kleene logic, so ``or: [region eq 'EU', cosign eq true]`` holds when the cosign is
    present even without a region. An UNKNOWN result is returned as ``passed=None``
    for the caller to decide, and is neither a pass nor a refusal: the authority manager
    reports it as ``indeterminate`` (or ``conflict`` for a missing ``ctx`` parameter). A
    prohibition ``NOT(when)`` on an absent operand is therefore not approved either (an
    authority gate can't approve on an undecidable prohibition, unlike ODRL's "a prohibition
    that doesn't apply"). A duty stays unfulfilled.
    Input after the expression fails the rule (``parse_rule`` with ``strict``): it would
    otherwise check only the leading part.
    """
    try:
        if 'ASSERT' not in rule:
            return RuleOutcome(False, (), "Rule must contain ASSERT clause")
        parse_rule(rule, strict=True)
        assert_part, ast = _parse_assert(rule)
        evaluator = Evaluator(obj, strict=True)
        result = evaluator.evaluate(ast)
        missing = tuple(dict.fromkeys(evaluator.missing))
        if result is UNKNOWN:
            return RuleOutcome(None, missing, None)
        passed = bool(result)
        return RuleOutcome(passed, missing, None if passed else f"Assertion failed: {assert_part}")
    except Exception as e:
        return RuleOutcome(False, (), f"DSL evaluation error: {e}")


class RuleTrailingInputError(CodedValueError):
    """A rule has input after its last recognised clause (strict parsing)."""

    code = 'rule_trailing_input'


def parse_rule(
    rule: str, *, source: Optional[str] = None, strict: bool = False,
) -> Dict[str, Any]:
    """Parse a full DSL rule into components.

    ``source`` identifies the rule (e.g. the policy) in diagnostics. With
    ``strict`` a rule with trailing input raises ``RuleTrailingInputError``
    (code and position as parameters) instead of ignoring the tail; policies
    are checked that way when they are saved.

    Returns dict with keys:
        - match_type: Entity type to match
        - where_clause: Optional WHERE condition AST
        - assert_clause: ASSERT condition AST
        - on_pass_actions: List of actions on success
        - on_fail_actions: List of actions on failure
        - trailing_input: ``None``, or ``{line, column, text}`` of the first
          token left over after the last clause (ignored unless ``strict``)
    """
    try:
        lexer = Lexer(rule)
        tokens = lexer.tokenize()
        parser = Parser(tokens)

        result: Dict[str, Any] = {
            'match_type': None,
            'where_clause': None,
            'assert_clause': None,
            'on_pass_actions': [],
            'on_fail_actions': [],
            'trailing_input': None,
        }

        # Parse MATCH clause
        if parser.current().type == TokenType.MATCH:
            parser.advance()
            parser.expect(TokenType.LPAREN)
            parser.expect(TokenType.IDENTIFIER)  # entity name
            parser.expect(TokenType.COLON)
            match_type = parser.expect(TokenType.IDENTIFIER).value
            parser.expect(TokenType.RPAREN)
            result['match_type'] = match_type

        # Parse WHERE clause
        if parser.current().type == TokenType.WHERE:
            parser.advance()
            result['where_clause'] = parser.parse_expression()

        # Parse ASSERT clause
        if parser.current().type == TokenType.ASSERT:
            parser.advance()
            result['assert_clause'] = parser.parse_expression()

        # Parse ON_PASS / ON_FAIL clauses. Both may appear in any order and may be
        # repeated (one action per line, as in the DSL guide); actions accumulate
        # in declaration order.
        while parser.current().type in (TokenType.ON_PASS, TokenType.ON_FAIL):
            clause = parser.advance().type
            key = 'on_pass_actions' if clause == TokenType.ON_PASS else 'on_fail_actions'
            result[key].extend(parse_actions(parser))

        # Leftover tokens usually mean unsupported syntax (e.g. `IS NOT NULL`)
        # truncated the rule. Strict parsing refuses them; otherwise they are
        # ignored, as before, but logged and reported in ``trailing_input``.
        if parser.current().type != TokenType.EOF:
            token = parser.current()
            text = token.value if token.value is not None else token.type.value
            result['trailing_input'] = {
                'line': token.line, 'column': token.column, 'text': str(text),
            }
            if strict:
                raise RuleTrailingInputError(
                    f"Rule has unparsed trailing input starting at line {token.line}, "
                    f"column {token.column} ({str(text)!r}); remove it or fix the syntax",
                    **result['trailing_input'],
                )
            logger.warning(
                "Compliance rule%s has unparsed trailing input starting at line %s, "
                "column %s (%r); it is ignored",
                f" of {source}" if source else "",
                token.line, token.column, text,
            )

        return result

    except RuleTrailingInputError:
        raise
    except Exception as e:
        raise ValueError(f"Failed to parse rule: {str(e)}")


def _tag_key(parser: Parser) -> str:
    """A tag action's key: an identifier or a quoted fully qualified name."""
    if parser.current().type == TokenType.STRING:
        if not parser.current().value.strip():
            raise parser.error("Tag key must not be empty")
        return parser.advance().value.strip()
    return parser.expect(TokenType.IDENTIFIER).value


RECIPIENT_REFERENCE = 'recipient'


def _notify_recipients(parser: Parser) -> str:
    """A NOTIFY action's recipients: a string, or ``recipient:name`` / ``recipient:'name'``.

    A reference is returned as ``recipient:<name>``, the same text as the quoted form.
    """
    current = parser.current()
    if current.type == TokenType.IDENTIFIER and current.value.lower() == RECIPIENT_REFERENCE:
        parser.advance()
        parser.expect(TokenType.COLON)
        if parser.current().type == TokenType.STRING:
            name = parser.advance().value
        else:
            name = parser.expect(TokenType.IDENTIFIER).value
            if parser.current().type == TokenType.DOT:
                # recipient:team.a would name 'team' and drop the rest
                raise parser.error(
                    "Quote a recipient name that isn't one word of letters, digits and "
                    "underscores: recipient:'name'"
                )
        if not name.strip():
            raise parser.error("Recipient name must not be empty")
        return f'recipient:{name.strip()}'
    return parser.expect(TokenType.STRING).value


def parse_actions(parser: Parser) -> List[Dict[str, Any]]:
    """Parse action list from current parser position."""
    actions = []

    while parser.current().type in (TokenType.PASS, TokenType.FAIL,
                                     TokenType.ASSIGN_TAG, TokenType.REMOVE_TAG,
                                     TokenType.NOTIFY):
        action_type = parser.advance().type

        if action_type == TokenType.PASS:
            actions.append({'type': 'PASS'})

        elif action_type == TokenType.FAIL:
            # FAIL can have optional message
            message = None
            if parser.current().type == TokenType.STRING:
                message = parser.advance().value
            actions.append({'type': 'FAIL', 'message': message})

        elif action_type == TokenType.ASSIGN_TAG:
            # ASSIGN_TAG key[: 'value']. The key is an identifier (a tag in the default
            # namespace) or a quoted fully qualified name ('namespace/name'). Without a
            # value only the key is assigned (an existing value is kept); '' clears it.
            key = _tag_key(parser)
            value = None
            if parser.current().type == TokenType.COLON:
                parser.advance()
                value = parser.expect(TokenType.STRING).value
            actions.append({'type': 'ASSIGN_TAG', 'key': key, 'value': value})

        elif action_type == TokenType.REMOVE_TAG:
            # REMOVE_TAG key (identifier or quoted 'namespace/name')
            key = _tag_key(parser)
            actions.append({'type': 'REMOVE_TAG', 'key': key})

        elif action_type == TokenType.NOTIFY:
            # NOTIFY 'recipients', or NOTIFY recipient:'name' for a Notification Recipient
            recipients = _notify_recipients(parser)
            actions.append({'type': 'NOTIFY', 'recipients': recipients})

    return actions
