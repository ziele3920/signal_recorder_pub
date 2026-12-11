import pytest

from src.plugins.devices.config_schema import ConfigField, TableColumn


@pytest.mark.parametrize(
    "default, value, problem",
    [
        (True, False, None),
        (True, "true", "'s' must be on or off (true/false), not 'true'"),
        (True, 1, "'s' must be on or off (true/false), not 1"),
        (5, 7, None),
        (5, 7.0, "'s' must be a whole number, not 7.0"),
        (5, True, "'s' must be a whole number, not True"),
        (5, "7", "'s' must be a whole number, not '7'"),
        (1.5, 2, None),  # an int is fine where a float is expected (JSON "35")
        (1.5, 2.5, None),
        (1.5, False, "'s' must be a number, not False"),
        (1.5, None, "'s' must be a number, not None"),
        ("x", "y", None),
        ("x", 3, "'s' must be text, not 3"),
    ],
)
def test_type_problem_of_scalar_settings(default, value, problem):
    assert ConfigField("s", default).type_problem(value) == problem


def test_type_problem_of_table_settings():
    table = ConfigField("rows", [], columns=(TableColumn("a", "A", 0),))
    assert table.is_table
    assert table.type_problem([{"a": 1}, {}]) is None
    assert table.type_problem([]) is None
    assert table.type_problem("a") == "'rows' must be a list of rows"
    assert table.type_problem([1]) == "'rows' must be a list of rows"


def test_default_value_is_a_copy():
    setting = ConfigField("rows", [{"a": 1}], columns=(TableColumn("a", "A", 0),))
    value = setting.default_value()
    value[0]["a"] = 99
    value.append({})
    assert setting.default == [{"a": 1}]


def test_make_row_uses_column_defaults_or_new_row():
    columns = (TableColumn("n", "N", 0), TableColumn("name", "Name", "x"))
    assert ConfigField("rows", [], columns=columns).make_row([]) == {"n": 0, "name": "x"}

    def next_row(rows):
        return {"n": len(rows), "name": f"row{len(rows)}"}

    custom = ConfigField("rows", [], columns=columns, new_row=next_row)
    assert custom.make_row([{}, {}]) == {"n": 2, "name": "row2"}
