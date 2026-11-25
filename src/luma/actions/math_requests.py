"""Interpret supported questions and calculate their answers locally."""

import math
import re
from dataclasses import dataclass

from luma.actions.calculator import (
    MAX_EXPRESSION_LENGTH,
    checked_number,
    decimal_points,
    evaluate_arithmetic,
    normalize_numbers,
)

_INTRO = re.compile(r"^(?:calculate|berechne|rechne(?: kurz)?|what is|what's|was ist|was sind|was ergibt)\s+")
_GERMAN = re.compile(
    r"\b(?:berechne|rechne|was (?:ist|sind|ergibt)|wie viel[ea]?|wurzel|grad|prozent|kubik\w+"
    r"|von|löse|addiere|volumen|fläche|umfang)\b",
)
_EXPLAIN = re.compile(r",?\s+(?:show (?:the )?steps|with steps|step by step|mit (?:rechenweg|schritten))$")
_UNSIGNED = r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:e[+-]?[0-9]+)?"
_NUMBER = rf"[+-]?{_UNSIGNED}"
_ADDITION = re.compile(rf"(?:(?:please )?add|(?:bitte )?addiere) ({_NUMBER}) (?:and|to|und|zu) ({_NUMBER})")
_PERCENT = re.compile(rf"({_NUMBER})\s*(?:%|percent|prozent)\s+(?:of|von)\s+(.+)")
_ROOT = re.compile(r"(?:(?:the|die) )?(?:square root(?: of)?|quadratwurzel(?: aus)?|wurzel(?: aus)?)\s+(.+)")
_TRIG = re.compile(r"(sin|cos|tan|sinus|cosine|kosinus|tangent|tangens)\s*(?:\((.+)\)| (.+))")
_ANGLES = re.compile(r"(.+?)\s*(°|degrees?|grad|rad|radians?|radiant|bogenmass)")
_EQUATION = re.compile(r"(?:solve |löse )?(.+?)(?:=| equals | gleich )(.+)")
_AFFINE = re.compile(rf"(?P<sign>[+-]?)\s*(?:(?P<factor>{_UNSIGNED})\s*\*?\s*)?x"
                     rf"(?:\s*(?P<operator>[+-])\s*(?P<offset>{_UNSIGNED}))?")
_CONVERT = re.compile(rf"(?:convert )?({_NUMBER})\s*([a-z²³23 ]+?)\s+(?:to|in)\s+([a-z²³23 ]+?)(?: um)?")
_ASK_UNIT = r"(?:how many ([a-z²³23 ]+?) (?:are )?in|wie viele? ([a-z²³23 ]+?) sind)\s+"
_HOW_MANY = re.compile(rf"{_ASK_UNIT}"
                       rf"({_NUMBER})\s*([a-z²³23 ]+)")
_HOW_MANY_START = re.compile(_ASK_UNIT)
_SHAPE = re.compile(
    r"(?:the )?(area|perimeter|volume|fläche|umfang|volumen)"
    r"(?:(?: of (?:a |the )?(?:rectangle|room|box|slab)(?: measuring)?"
    r"| (?:eines|einer) (?:raumes?|raums|zimmers?|rechtecks?|platte) (?:mit|von))?\s+)(.+)",
)
_DIMENSIONS = re.compile(rf"({_NUMBER})\s*(?:by|x|\*)\s*({_NUMBER})"
                         rf"(?:\s*(?:by|x|\*)\s*({_NUMBER}))?\s*([a-z]+)")
_ONLY_ARITHMETIC = re.compile(r"[0-9e.,+*/^()×÷−\- ]+")
_MATH_START = re.compile(
    r"(?:(?:(?:the|die) )?(?:square root|quadratwurzel|wurzel|"
    r"(?:area|perimeter|volume)\s+(?:of (?:a |the )?(?:rectangle|room|box|slab)|[0-9])"
    r"|(?:fläche|umfang|volumen)\s+(?:eines|einer|[0-9]))\b"
    r"|(?:sin|cos|tan|sinus|cosine|kosinus|tangent|tangens)(?=[ (])|sqrt\("
    r"|(?:solve |löse )(?=[+\-0-9x])"
    r"|convert\s+[+\-]?[0-9]"
    r"|[+\-]?[0-9]+(?:[.,][0-9]+)?\s*(?:%|percent\b|prozent\b))",
)


@dataclass(frozen=True)
class Unit:
    symbol: str
    factor: float
    dimension: int


_UNITS: dict[str, Unit] = {}
for symbol, factor, dimension, aliases in (
    ("mm", 0.001, 1, "millimeter|millimeters|millimetre|millimetres|millimetern"),
    ("cm", 0.01, 1, "centimeter|centimeters|centimetre|centimetres|zentimeter|zentimetern"),
    ("m", 1.0, 1, "meter|meters|metre|metres|metern"),
    ("km", 1000.0, 1, "kilometer|kilometers|kilometre|kilometres|kilometern"),
    ("in", 0.0254, 1, "inch|inches|zoll"),
    ("ft", 0.3048, 1, "foot|feet|fuss"),
    ("m²", 1.0, 2, "m2|square meter|square meters|square metre|square metres|quadratmeter"),
    ("cm²", 0.0001, 2, "cm2|square centimeter|square centimeters|quadratzentimeter"),
    ("m³", 1.0, 3, "m3|cubic meter|cubic meters|cubic metre|cubic metres|kubikmeter"),
    ("cm³", 0.000001, 3, "cm3|cubic centimeter|cubic centimeters|kubikzentimeter"),
    ("L", 0.001, 3, "liter|liters|litre|litres"),
    ("mL", 0.000001, 3, "milliliter|milliliters|millilitre|millilitres"),
):
    unit = Unit(symbol, factor, dimension)
    _UNITS.update(dict.fromkeys((symbol.casefold(), *aliases.split("|")), unit))


@dataclass(frozen=True)
class CalculationReply:
    text: str
    success: bool = True


class InvalidCalculation(ValueError):
    def __init__(self, english: str, german: str) -> None:
        super().__init__(english)
        self.german = german


def is_calculation_request(text: str) -> bool:
    expression = " ".join(text[:MAX_EXPRESSION_LENGTH + 1].casefold().rstrip(".!?").split())
    expression = _EXPLAIN.sub("", _INTRO.sub("", expression))
    arithmetic = normalize_numbers(expression.removesuffix("="))
    units = _HOW_MANY_START.match(expression)
    conversion = _CONVERT.fullmatch(arithmetic)
    return bool(
        _MATH_START.match(expression)
        or _ADDITION.fullmatch(arithmetic)
        or (units and (units[1] or units[2]) in _UNITS)
        or (conversion and conversion[2] in _UNITS and conversion[3] in _UNITS)
        or (_ONLY_ARITHMETIC.fullmatch(arithmetic) and any(symbol in arithmetic for symbol in "+-*/^"))
        or (re.fullmatch(r"[0-9ex. ,+\-*=]+", expression) and "x" in expression and "=" in expression)
    )


def _format(value: float) -> str:
    return str(value) if isinstance(value, int) else format(value or 0.0, ".12g")


def _number(value: str) -> int | float:
    return checked_number(float(value) if "." in value or "e" in value else int(value))


def _unit(name: str) -> Unit:
    if name not in _UNITS:
        raise InvalidCalculation("Choose a supported length, area, or volume unit.",
                                 "Wähle eine unterstützte Längen-, Flächen- oder Volumeneinheit.")
    return _UNITS[name]


def _convert(value: str, source: str, target: str) -> tuple[str, str]:
    start, end = _unit(source), _unit(target)
    if start.dimension != end.dimension:
        raise InvalidCalculation("Use units for the same physical quantity.", "Wähle Einheiten derselben Messgrösse.")
    number = _number(value)
    factor = start.factor / end.factor
    result = checked_number(number * factor)
    return f"{_format(result)} {end.symbol}", f"{_format(number)} × {_format(factor)} = {_format(result)} {end.symbol}"


def _affine(text: str) -> tuple[int | float, int | float]:
    if re.fullmatch(_NUMBER, text):
        return 0, _number(text)
    match = _AFFINE.fullmatch(text)
    if match is None:
        raise InvalidCalculation("Enter a linear equation in x, such as 2x + 5 = 17.",
                                 "Gib eine lineare Gleichung mit x ein, zum Beispiel 2x + 5 = 17.")
    sign, factor, operator, offset = match.groups()
    return (-1 if sign == "-" else 1) * _number(factor or "1"), _number((operator or "") + (offset or "0"))


def _solve(left: str, right: str) -> tuple[str, str]:
    left_x, left_offset = _affine(left.strip())
    right_x, right_offset = _affine(right.strip())
    coefficient = checked_number(left_x - right_x)
    if coefficient == 0:
        raise InvalidCalculation("The equation has no unique solution.", "Die Gleichung hat keine eindeutige Lösung.")
    delta = checked_number(right_offset - left_offset)
    solution = _format(checked_number(delta / coefficient))
    return f"x = {solution}", f"{_format(coefficient)}x = {_format(delta)} → x = {solution}"


def _geometry(kind: str, dimensions: str) -> tuple[str, str]:
    match = _DIMENSIONS.fullmatch(dimensions)
    is_volume = kind in {"volume", "volumen"}
    if match is None or bool(match[3]) != is_volume:
        raise InvalidCalculation(
            "Enter two lengths for area or perimeter, or three for volume, followed by a unit.",
            "Gib zwei Längen für Fläche oder Umfang oder drei für Volumen an, gefolgt von einer Einheit.",
        )
    unit = _unit(match[4])
    lengths = [_number(value) for value in match.groups()[:3] if value is not None]
    if unit.dimension != 1 or any(not 0 < length * unit.factor <= 1_000_000 for length in lengths):
        raise InvalidCalculation("Use positive lengths of at most 1,000 km.",
                                 "Verwende positive Längen bis 1.000 km.")
    if kind in {"perimeter", "umfang"}:
        result = f"{_format(2 * sum(lengths))} {unit.symbol}"
        return result, f"2 × ({' + '.join(map(_format, lengths))}) = {result}"
    exponent = "³" if is_volume else "²"
    result = f"{_format(math.prod(lengths))} {unit.symbol}{exponent}"
    return result, f"{' × '.join(map(_format, lengths))} = {result}"


def _compute(text: str, german: bool) -> tuple[str, str]:
    if match := _PERCENT.fullmatch(text):
        base = evaluate_arithmetic(match[2], german=german)
        rate = _number(match[1])
        result = _format(checked_number(rate / 100 * base))
        return result, f"{_format(rate)} ÷ 100 × {_format(base)} = {result}"
    if match := _ROOT.fullmatch(text):
        value = evaluate_arithmetic(match[1], german=german)
        result = _format(math.sqrt(value))
        return result, f"√{_format(value)} = {result}"
    if match := _TRIG.fullmatch(text):
        angle = _ANGLES.fullmatch((match[2] or match[3]).strip())
        if angle is None:
            raise InvalidCalculation("Specify degrees or radians, for example sin 30 degrees.",
                                     "Gib Grad oder Radiant an, zum Beispiel sin 30 Grad.")
        value = evaluate_arithmetic(angle[1], german=german)
        degrees = angle[2] in {"°", "degree", "degrees", "grad"}
        if abs(value) > (360_000 if degrees else 2_000 * math.pi):
            raise InvalidCalculation("Use an angle within 1,000 turns.", "Verwende einen Winkel bis 1.000 Umdrehungen.")
        radians = math.radians(value) if degrees else value
        operation = {"sin": math.sin, "cos": math.cos, "kos": math.cos, "tan": math.tan}[match[1][:3]]
        if operation is math.tan and math.isclose(math.cos(radians), 0, abs_tol=1e-12):
            raise InvalidCalculation("Tangent is undefined at this angle.", "Der Tangens ist für diesen Winkel undefiniert.")
        value_text = _format(value)
        result = operation(radians)
        answer = _format(0.0 if abs(result) < 1e-15 else result)
        return answer, f"{operation.__name__}({value_text}{'°' if degrees else ' rad'}) = {answer}"
    if match := _SHAPE.fullmatch(text):
        return _geometry(*match.groups())
    if match := _HOW_MANY.fullmatch(text):
        return _convert(match[3], match[4], match[1] or match[2])
    if match := _CONVERT.fullmatch(text):
        return _convert(*match.groups())
    if match := _EQUATION.fullmatch(text):
        return _solve(*match.groups())
    expression = text.rstrip("= ")
    if match := _ADDITION.fullmatch(expression):
        expression = f"{match[1]} + {match[2]}"
    number = evaluate_arithmetic(expression, german=german)
    answer = str(number)
    return answer, f"{expression} = {answer}"


def answer_calculation(expression: str, *, context: str = "") -> CalculationReply:
    german = bool(_GERMAN.search((context[:MAX_EXPRESSION_LENGTH] + " " + expression[:MAX_EXPRESSION_LENGTH]).casefold()))
    try:
        if len(expression) > MAX_EXPRESSION_LENGTH:
            raise InvalidCalculation("Shorten the calculation to 256 characters.",
                                     "Kürze die Berechnung auf 256 Zeichen.")
        text = normalize_numbers(expression)
        steps = _EXPLAIN.search(text)
        text = _INTRO.sub("", _EXPLAIN.sub("", text))
        result, explanation = _compute(decimal_points(text, german=german), german)
        return CalculationReply(f"{result}\n\n{explanation}" if steps else result)
    except InvalidCalculation as error:
        return CalculationReply(error.german if german else str(error), False)
    except ZeroDivisionError:
        return CalculationReply("Division durch null ist undefiniert." if german else "Division by zero is undefined.", False)
    except (SyntaxError, ArithmeticError, ValueError):
        return CalculationReply(
            "Prüfe die Zahlen, Einheiten und Rechenzeichen." if german else "Check the numbers, units, and operators.",
            False,
        )
