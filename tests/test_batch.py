"""Unit tests for batch execution — no Chrome needed."""
import pytest
from agent_browser.commands.batch import _interpolate_vars, _check_condition


class TestInterpolateVars:
    def test_simple_string(self):
        assert _interpolate_vars("hello ${name}", {"name": "world"}) == "hello world"

    def test_dict_values(self):
        result = _interpolate_vars({"url": "https://${host}/api"}, {"host": "example.com"})
        assert result == {"url": "https://example.com/api"}

    def test_nested_dict(self):
        result = _interpolate_vars({"a": {"b": "${x}"}}, {"x": "42"})
        assert result == {"a": {"b": "42"}}

    def test_list_values(self):
        result = _interpolate_vars(["${a}", "${b}"], {"a": "1", "b": "2"})
        assert result == ["1", "2"]

    def test_no_vars(self):
        assert _interpolate_vars({"key": "value"}, {}) == {"key": "value"}

    def test_missing_var_unchanged(self):
        assert _interpolate_vars("${missing}", {"other": "x"}) == "${missing}"

    def test_dict_value_serialized(self):
        result = _interpolate_vars("data=${obj}", {"obj": {"k": "v"}})
        assert '"k"' in result and '"v"' in result


class TestCheckCondition:
    def test_eq_match(self):
        assert _check_condition("hello", "==", "hello") is True

    def test_eq_mismatch(self):
        assert _check_condition("a", "==", "b") is False

    def test_neq(self):
        assert _check_condition("a", "!=", "b") is True

    def test_exists_present(self):
        assert _check_condition(42, "exists", None) is True

    def test_exists_none(self):
        assert _check_condition(None, "exists", None) is False

    def test_truthy_true(self):
        assert _check_condition("non-empty", "truthy", None) is True

    def test_truthy_false(self):
        assert _check_condition("", "truthy", None) is False
        assert _check_condition(0, "truthy", None) is False
        assert _check_condition([], "truthy", None) is False

    def test_unknown_op(self):
        assert _check_condition("a", "~=", "b") is False
