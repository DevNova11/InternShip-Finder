"""Fixtures are real responses recorded by tools/record_fixtures.py. No test hardcodes a company or result."""
import json
from datetime import date
from pathlib import Path

import pytest

from src.models import Posting

FIX = Path(__file__).parent / "fixtures"
TODAY = date(2026, 12, 14)  # the day the fixtures were recorded


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


@pytest.fixture
def today():
    return TODAY


@pytest.fixture
def postings():
    return [Posting(**d) for d in load("postings.json")]


@pytest.fixture
def pages():
    return load("fetch_pages.json")


@pytest.fixture
def verify_data():
    return load("verify_fetch.json")


@pytest.fixture
def board():
    return load("greenhouse_board.json")
