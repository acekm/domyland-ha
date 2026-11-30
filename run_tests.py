"""Run pytest-homeassistant-custom-component 0.13.375 (built for 2026.10) against HA 2026.11.0.

Two import shims: HA must alias httpx before plugins import it, and a logger
helper moved in 2026.11. Install the plugin with --no-deps (see README).
"""
import sys
import homeassistant  # aliases httpx -> httpx2 before plugins import httpx
import homeassistant.components.logger as logger
from homeassistant.components.logger import helpers
logger._clear_logger_overwrites = helpers._clear_logger_overwrites
import pytest
sys.exit(pytest.main(["-q", "-p", "no:cacheprovider", "--tb=short", *sys.argv[1:]]))
