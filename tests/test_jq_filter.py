"""Unit tests for jq_filter module — no Chrome needed."""

import pytest

from agent_browser.jq_filter import JqFilterError, apply_filter, format_output


class TestBasicPaths:
    def test_identity(self):
        assert apply_filter({"a": 1}, ".") == {"a": 1}

    def test_empty_expr(self):
        assert apply_filter({"a": 1}, "") == {"a": 1}

    def test_field_access(self):
        assert apply_filter({"ok": True, "data": {"url": "x"}}, ".data.url") == "x"

    def test_nested_field(self):
        data = {"a": {"b": {"c": 42}}}
        assert apply_filter(data, ".a.b.c") == 42

    def test_missing_field(self):
        assert apply_filter({"a": 1}, ".b") is None

    def test_array_index(self):
        assert apply_filter({"items": [10, 20, 30]}, ".items[0]") == 10

    def test_negative_index(self):
        assert apply_filter({"items": [10, 20, 30]}, ".items[-1]") == 30

    def test_iterate_array(self):
        assert apply_filter([1, 2, 3], ".[]") == [1, 2, 3]

    def test_iterate_dict(self):
        result = apply_filter({"a": 1, "b": 2}, ".[]")
        assert set(result) == {1, 2}


class TestPipe:
    def test_simple_pipe(self):
        data = {"data": {"items": [{"name": "a"}, {"name": "b"}]}}
        result = apply_filter(data, ".data.items | .[] | .name")
        assert result == ["a", "b"]

    def test_pipe_with_index(self):
        data = {"items": [{"x": 1}, {"x": 2}]}
        assert apply_filter(data, ".items[1].x") == 2


class TestSelect:
    def test_select_eq(self):
        data = [{"status": 200}, {"status": 404}, {"status": 200}]
        result = apply_filter(data, "select(.status == 200)")
        assert len(result) == 2

    def test_select_neq(self):
        data = [{"ok": True}, {"ok": False}]
        result = apply_filter(data, "select(.ok != false)")
        assert len(result) == 1

    def test_select_gt(self):
        data = [{"size": 10}, {"size": 100}, {"size": 5}]
        result = apply_filter(data, "select(.size > 50)")
        assert result == [{"size": 100}]


class TestErrors:
    def test_unclosed_bracket(self):
        with pytest.raises(JqFilterError):
            apply_filter({"a": [1]}, ".a[0")

    def test_unsupported_expr(self):
        with pytest.raises(JqFilterError):
            apply_filter({}, "keys")

    def test_iterate_non_iterable(self):
        with pytest.raises(JqFilterError):
            apply_filter(42, ".[]")


class TestFormatOutput:
    def test_string_passthrough(self):
        assert format_output("hello") == "hello"

    def test_dict_json(self):
        result = format_output({"a": 1})
        assert '"a"' in result

    def test_list_json(self):
        result = format_output([1, 2])
        assert "1" in result and "2" in result
