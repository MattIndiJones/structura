"""Load the optional Yahoo library only when a consumer needs its API."""

from importlib import import_module
from importlib.util import find_spec


AVAILABLE = find_spec("yfinance") is not None


def __getattr__(name):
    if name not in {"Ticker", "Search", "download"}:
        raise AttributeError(name)
    return getattr(import_module("yfinance"), name)
