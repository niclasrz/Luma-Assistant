import ast
import math
import operator
import re

MAX_EXPRESSION_LENGTH = 256
_MAX_MAGNITUDE = 10**100
_MAX_EXPONENT = 128

# Evaluate only the explicitly allowed arithmetic operators.
OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
}


NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4,
    "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
    "null": 0, "eins": 1, "ein": 1, "eine": 1, "zwei": 2,
    "drei": 3, "vier": 4, "fünf": 5, "sechs": 6, "sieben": 7,
    "acht": 8, "neun": 9, "zehn": 10,
    "elf": 11, "zwölf": 12, "dreizehn": 13, "vierzehn": 14, "fünfzehn": 15,
    "sechzehn": 16, "siebzehn": 17, "achtzehn": 18, "neunzehn": 19, "zwanzig": 20,
}


def normalize_numbers(expression: str) -> str:
    """Normalize supported spoken numbers and operators into an expression."""

    expression = " ".join(expression.casefold().strip().rstrip(".!?").split())
    expression = expression.translate(str.maketrans({"×": "*", "÷": "/", "−": "-", "^": "**"}))

    # Convert standalone English/German number words without changing other text.
    expression = re.sub(
        r"\b\w+\b",
        lambda match: str(NUMBER_WORDS.get(match.group(), match.group())),
        expression,
    )
    expression = re.sub(r"(?<=[0-9]) (?:point|komma) (?=[0-9])", ".", expression)
    # Whisper can emit a spaced ASCII x between numbers for spoken multiplication.
    expression = re.sub(r"(?<=[0-9]) x (?=[+-]?(?:[0-9]|\.[0-9]))", " * ", expression)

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


def decimal_points(text: str, *, german: bool) -> str:
    if re.search(r"[0-9][0-9.,]*[.,][0-9]+[.,][0-9]", text) or (
        not german and re.search(r"(?<=[0-9]),[0-9]{3}(?![0-9])", text)
    ):
        raise ValueError("Use a decimal separator without digit grouping.")
    return re.sub(r"(?<=[0-9]),(?=[0-9])", ".", text)


def checked_number(value: float) -> int | float:
    if type(value) not in (int, float) or abs(value) > _MAX_MAGNITUDE or not math.isfinite(value):
        raise ValueError("This number is outside the supported range.")
    return value


def _evaluate(node: ast.AST) -> int | float:
    """Evaluate a supported arithmetic AST node."""

    # Numbers, such as 5 or 2.5.
    if isinstance(node, ast.Constant):
        if (
            isinstance(node.value, (int, float))
            and not isinstance(node.value, bool)
        ):
            return checked_number(node.value)

        raise ValueError("Unsupported value")

    # Binary arithmetic, such as 5 + 3.
    if isinstance(node, ast.BinOp):
        operation = OPERATORS.get(type(node.op))

        if operation is None:
            raise ValueError("Unsupported operator")

        left = _evaluate(node.left)
        right = _evaluate(node.right)

        if isinstance(node.op, ast.Pow) and abs(right) > _MAX_EXPONENT:
            raise ValueError("Use an exponent between −128 and 128.")
        return checked_number(operation(left, right))

    # Unary negative numbers, such as -5.
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, (ast.USub, ast.UAdd))
    ):
        value = _evaluate(node.operand)
        return -value if isinstance(node.op, ast.USub) else value

    if (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "sqrt"
        and len(node.args) == 1 and not node.keywords
    ):
        return math.sqrt(_evaluate(node.args[0]))

    raise ValueError("Unsupported expression")


def evaluate_arithmetic(expression: str, *, german: bool = False) -> int | float:
    if len(expression) > MAX_EXPRESSION_LENGTH:
        raise ValueError("The expression is too long.")
    expression = decimal_points(normalize_numbers(expression), german=german)
    if not re.fullmatch(r"(?:[0-9e.+*/()\- ]|sqrt)+", expression):
        raise ValueError("Use numbers and supported arithmetic operators.")
    tree = ast.parse(expression, mode="eval")
    if sum(1 for _ in ast.walk(tree)) > 96:
        raise ValueError("The expression has too many operations.")
    return _evaluate(tree.body)


def calculate(expression: str) -> int | float | None:
    """Safely evaluate arithmetic for existing numeric callers."""
    try:
        return evaluate_arithmetic(expression)
    except (SyntaxError, ValueError, ArithmeticError):
        return None
