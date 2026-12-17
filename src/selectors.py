"""Loader for externalized DOM selectors (`assets/selectors.json`).

Checks `APP_DIR/selectors.json` first (allowing hotfix overrides in `config/`
without rebuilding the executable), then falls back to `ASSETS_DIR/selectors.json`,
and finally to each module's built-in defaults if missing or malformed.
"""

import json
import os

from selenium.webdriver.common.by import By

from .config import APP_DIR, ASSETS_DIR

_BY_MAP = {
    "id": By.ID,
    "css": By.CSS_SELECTOR,
    "css_selector": By.CSS_SELECTOR,
    "xpath": By.XPATH,
    "name": By.NAME,
    "class": By.CLASS_NAME,
    "tag": By.TAG_NAME,
}

_CACHE = None


def load_selectors(force_reload=False):
    """Return the parsed selectors dict, or `{}` if unavailable."""
    global _CACHE
    if _CACHE is not None and not force_reload:
        return _CACHE

    candidates = []
    if APP_DIR:
        candidates.append(os.path.join(APP_DIR, "selectors.json"))
    if ASSETS_DIR:
        candidates.append(os.path.join(ASSETS_DIR, "selectors.json"))

    for path in candidates:
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    _CACHE = data
                    return _CACHE
            except Exception:
                continue

    _CACHE = {}
    return _CACHE


def get_section(name):
    """Return a top-level section dict from `selectors.json` (or `{}`)."""
    data = load_selectors()
    section = data.get(name)
    return section if isinstance(section, dict) else {}


def parse_locators(raw_list, fallback):
    """Convert `[[by_name, value], ...]` entries into Selenium `(By.*, value)` tuples."""
    if not isinstance(raw_list, list):
        return fallback
    parsed = []
    for item in raw_list:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        by_key = str(item[0]).strip().lower()
        val = str(item[1]).strip()
        by_const = _BY_MAP.get(by_key)
        if by_const and val:
            parsed.append((by_const, val))
    return tuple(parsed) if parsed else fallback
