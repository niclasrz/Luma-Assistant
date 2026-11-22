import ast
import operator
import re

# Evaluate only the explicitly allowed arithmetic operators.
OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}


NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4,
    "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10,
    "null": 0, "eins": 1, "ein": 1, "eine": 1, "zwei": 2,
    "drei": 3, "vier": 4, "fünf": 5, "sechs": 6, "sieben": 7,
    "acht": 8, "neun": 9, "zehn": 10,
}


def _normalize_expression(expression: str) -> str:
    """Normalize supported spoken numbers and operators into an expression."""

    expression = expression.casefold().strip().rstrip(".!?")

    # Convert standalone English/German number words without changing other text.
    expression = re.sub(
        r"\b\w+\b",
        lambda match: str(NUMBER_WORDS.get(match.group(), match.group())),
        expression,
    )

    replacements = {
        " plus ": " + ",
        " minus ": " - ",
        " times ": " * ",
        " multiplied by ": " * ",
        " divided by ": " / ",
        " mal ": " * ",
        " geteilt durch ": " / ",
    }

    for spoken, symbol in replacements.items():
        expression = expression.replace(
            spoken,
            symbol,
        )

    return expression


def _evaluate(node: ast.AST) -> int | float:
    """Evaluate a supported arithmetic AST node."""

    # Numbers, such as 5 or 2.5.
    if isinstance(node, ast.Constant):
        if (
            isinstance(node.value, (int, float))
            and not isinstance(node.value, bool)
        ):
            return node.value

        raise ValueError("Unsupported value")

    # Binary arithmetic, such as 5 + 3.
    if isinstance(node, ast.BinOp):
        operation = OPERATORS.get(type(node.op))

        if operation is None:
            raise ValueError("Unsupported operator")

        left = _evaluate(node.left)
        right = _evaluate(node.right)

        return operation(left, right)

    # Unary negative numbers, such as -5.
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.USub)
    ):
        return -_evaluate(node.operand)

    raise ValueError("Unsupported expression")


def calculate(
    expression: str,
) -> int | float | None:
    """Safely evaluate a supported arithmetic expression."""

    try:
        expression = _normalize_expression(
            expression
        )

        tree = ast.parse(
            expression,
            mode="eval",
        )

        return _evaluate(tree.body)

    except (
        SyntaxError,
        ValueError,
        ZeroDivisionError,
    ):
        return None