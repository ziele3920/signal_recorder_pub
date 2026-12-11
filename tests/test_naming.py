import pytest

from src.naming import name_problem


@pytest.mark.parametrize("name", ["Sim", "Muse S #1 (left)", "DT9800-2", "a_b.c", "Zażółć", "CON"])
def test_valid_names(name):
    assert name_problem(name) is None


@pytest.mark.parametrize(
    "name, problem",
    [
        ("", "must not be empty"),
        ("   ", "must not be empty"),
        ("a/b", "must not contain '/'"),
        ("a:b", "must not contain ':'"),
        ("a\\b", "must not contain '\\'"),
        ('a"b', "must not contain '\"'"),
        ("a*", "must not contain '*'"),
        ("<x>", "must not contain '<' '>'"),
        ("a|b?", "must not contain '|' '?'"),
        ("tab\there", "must not contain control characters"),
    ],
)
def test_invalid_names(name, problem):
    assert name_problem(name) == problem
