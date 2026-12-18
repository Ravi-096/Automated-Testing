"""Stub generator for future API-level test generation."""

from __future__ import annotations

from webtest.config import WebTestConfig
from webtest.generators.base import BaseGenerator, register_generator
from webtest.model.schema import AppModel, TestCase


@register_generator
class APIGenerator(BaseGenerator):
    """Placeholder plugin for future OpenAPI/network-observed API test generation."""

    name = "api"

    def generate(self, model: AppModel, config: WebTestConfig) -> list[TestCase]:
        _ = (model, config)
        return []

