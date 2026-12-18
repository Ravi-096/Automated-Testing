"""Stub generator for future LLM-assisted test generation."""

from __future__ import annotations

from webtest.config import WebTestConfig
from webtest.generators.base import BaseGenerator, register_generator
from webtest.model.schema import AppModel, TestCase


@register_generator
class LLMGenerator(BaseGenerator):
    """Placeholder plugin for future LLM-assisted semantic test generation."""

    name = "llm"

    def generate(self, model: AppModel, config: WebTestConfig) -> list[TestCase]:
        _ = (model, config)
        return []

