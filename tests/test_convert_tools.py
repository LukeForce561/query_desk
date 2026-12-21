"""Tests for AnthropicProvider._convert_tools — OpenAI→Anthropic tool schema conversion.

This is a pure static method, so it's ideal for fast unit tests.
"""

from __future__ import annotations

from query_desk.llm.openai_compatible import AnthropicProvider


class TestConvertTools:
    def test_none_returns_none(self):
        assert AnthropicProvider._convert_tools(None) is None

    def test_empty_list_returns_none(self):
        """`not tools` is True for both None and empty list, so both return None.

        This documents the current behavior — the function treats empty and
        absent as equivalent.
        """
        assert AnthropicProvider._convert_tools([]) is None

    def test_basic_function_conversion(self):
        tools = [
            {
                "type": "function",
                "function": {
                    "name": "get_weather",
                    "description": "Get the current weather",
                    "parameters": {
                        "type": "object",
                        "properties": {"city": {"type": "string"}},
                        "required": ["city"],
                    },
                },
            }
        ]
        result = AnthropicProvider._convert_tools(tools)
        assert len(result) == 1
        assert result[0]["name"] == "get_weather"
        assert result[0]["description"] == "Get the current weather"
        assert result[0]["input_schema"]["type"] == "object"
        assert "city" in result[0]["input_schema"]["properties"]
        assert result[0]["input_schema"]["required"] == ["city"]

    def test_non_function_tools_passed_through(self):
        """Anthropic's native tool format (non-OpenAI) should pass through unchanged."""
        tools = [{"name": "custom", "input_schema": {"type": "object"}}]
        result = AnthropicProvider._convert_tools(tools)
        assert result == tools

    def test_multiple_tools(self):
        tools = [
            {"type": "function", "function": {"name": "a", "description": "A", "parameters": {}}},
            {"type": "function", "function": {"name": "b", "description": "B", "parameters": {}}},
        ]
        result = AnthropicProvider._convert_tools(tools)
        assert [t["name"] for t in result] == ["a", "b"]

    def test_missing_function_field(self):
        """A tool without a 'function' wrapper should be handled gracefully."""
        tools = [{"type": "function"}]
        result = AnthropicProvider._convert_tools(tools)
        assert result[0]["name"] == ""
        assert result[0]["description"] == ""

    def test_parameters_default_to_object(self):
        """If no parameters are given, input_schema defaults to {'type': 'object'}."""
        tools = [{"type": "function", "function": {"name": "x"}}]
        result = AnthropicProvider._convert_tools(tools)
        assert result[0]["input_schema"] == {"type": "object"}
