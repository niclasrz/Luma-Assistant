from luma.actions.calculator import calculate


def test_calculate_addition():
    assert calculate("5 + 3") == 8


def test_calculate_respects_parentheses():
    assert calculate("(5 + 3) * 2") == 16


def test_calculate_division_by_zero_returns_none():
    assert calculate("5 / 0") is None


def test_calculate_rejects_unsupported_expression():
    assert calculate("2 ** 8") is None


def test_calculate_spoken_expression():
    assert calculate("5 plus 8.") == 13
  
    
def test_calculate_german_multiplication():
    result = calculate("5 mal 3")

    assert result == 15


def test_calculate_german_division():
    result = calculate("10 geteilt durch 2")

    assert result == 5

def test_english_spoken_number_words():
    assert calculate("five plus three") == 8
    assert calculate("ten minus three") == 7
    assert calculate("five divided by two") == 2.5


def test_german_spoken_number_words():
    assert calculate("fünf plus fünf") == 10
    assert calculate("zwei mal vier") == 8


def test_unknown_number_words_are_not_guessed():
    assert calculate("five plus banana") is None
    assert calculate("one hundred plus two") is None
