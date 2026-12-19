"""Basic arithmetic helpers."""

import os


def add(a, b):
    return a + b


def multiply(a, b):
    return a * b


def api_key_from_env():
    return os.environ.get("CALCULATOR_API_KEY", "")
