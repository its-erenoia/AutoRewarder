"""Regional geolocation and live trending-topics fetcher for AutoRewarder.

Detects the user's real country, city, and native language from their IP
address (so changing Windows OS region/language does not mislead query
generation) and pulls live regional search trends from Google Trends RSS.
"""

import random
import xml.etree.ElementTree as ET
import requests

from .locale import detect_system_locale

_CACHED_GEO = None

COUNTRY_TO_LOCALE = {
    "EG": "ar-EG",
    "SA": "ar-SA",
    "AE": "ar-AE",
    "KW": "ar-KW",
    "QA": "ar-QA",
    "BH": "ar-BH",
    "OM": "ar-OM",
    "JO": "ar-JO",
    "LB": "ar-LB",
    "IQ": "ar-IQ",
    "MA": "ar-MA",
    "DZ": "ar-DZ",
    "TN": "ar-TN",
    "LY": "ar-LY",
    "SD": "ar-SD",
    "YE": "ar-YE",
    "PS": "ar-PS",
    "US": "en-US",
    "GB": "en-GB",
    "CA": "en-CA",
    "AU": "en-AU",
    "NZ": "en-NZ",
    "IE": "en-IE",
    "IN": "en-IN",
    "FR": "fr-FR",
    "DE": "de-DE",
    "ES": "es-ES",
    "MX": "es-MX",
    "AR": "es-AR",
    "IT": "it-IT",
    "PT": "pt-PT",
    "BR": "pt-BR",
    "NL": "nl-NL",
    "BE": "nl-BE",
    "TR": "tr-TR",
    "RU": "ru-RU",
    "PL": "pl-PL",
    "JP": "ja-JP",
    "KR": "ko-KR",
    "ID": "id-ID",
    "TH": "th-TH",
    "VN": "vi-VN",
}


def detect_geo_info(settings=None):
    """
    Detect real IP geolocation: {"country_code": "EG", "country": "Egypt", "city": "..."}.
    """
    global _CACHED_GEO
    settings = settings or {}

    raw = str(settings.get("search_locale") or "").strip()
    if raw and raw.lower() != "auto" and "-" in raw:
        cc = raw.split("-")[-1].strip().upper()
        if len(cc) == 2 and cc.isalpha():
            return {"country_code": cc, "country": cc, "city": ""}

    if _CACHED_GEO is not None:
        return _CACHED_GEO

    try:
        resp = requests.get(
            "https://ipwho.is/",
            timeout=4,
        )
        if resp.status_code == 200:
            data = resp.json()
            if data.get("success") is True and data.get("country_code"):
                _CACHED_GEO = {
                    "country_code": str(data["country_code"]).upper(),
                    "country": str(data.get("country") or data["country_code"]),
                    "city": str(data.get("city") or ""),
                }
                return _CACHED_GEO
    except Exception:
        pass

    try:
        resp = requests.get("https://ipinfo.io/country", timeout=3)
        if resp.status_code == 200:
            cc = (resp.text or "").strip().upper()
            if len(cc) == 2 and cc.isalpha():
                _CACHED_GEO = {"country_code": cc, "country": cc, "city": ""}
                return _CACHED_GEO
    except Exception:
        pass

    for loc in (settings.get("detected_locale"), detect_system_locale()):
        if loc and "-" in str(loc):
            cc = str(loc).split("-")[-1].strip().upper()
            if len(cc) == 2 and cc.isalpha():
                return {"country_code": cc, "country": cc, "city": ""}

    return {"country_code": "US", "country": "United States", "city": ""}


def detect_region_code(settings=None, logger=None):
    """Return 2-letter ISO country code from IP / settings."""
    return detect_geo_info(settings)["country_code"]


def resolve_ip_locale(settings=None):
    """
    When search_locale is 'auto', prefer the native language of the user's
    real IP country (e.g. EG -> ar-EG) so queries match both location & language.
    """
    settings = settings or {}
    raw = str(settings.get("search_locale") or "").strip()
    if raw and raw.lower() != "auto":
        return raw

    cc = detect_region_code(settings)
    return COUNTRY_TO_LOCALE.get(cc, "")


COUNTRY_TOP_LANGUAGES = {
    "EG": ("Arabic", "English"),
    "SA": ("Arabic", "English"),
    "AE": ("Arabic", "English"),
    "KW": ("Arabic", "English"),
    "QA": ("Arabic", "English"),
    "BH": ("Arabic", "English"),
    "OM": ("Arabic", "English"),
    "JO": ("Arabic", "English"),
    "LB": ("Arabic", "English"),
    "IQ": ("Arabic", "English"),
    "PS": ("Arabic", "English"),
    "MA": ("Arabic", "French"),
    "DZ": ("Arabic", "French"),
    "TN": ("Arabic", "French"),
    "CA": ("English", "French"),
    "US": ("English", "Spanish"),
    "IN": ("English", "Hindi"),
    "DE": ("German", "English"),
    "FR": ("French", "English"),
    "ES": ("Spanish", "English"),
    "IT": ("Italian", "English"),
    "NL": ("Dutch", "English"),
    "TR": ("Turkish", "English"),
    "BR": ("Portuguese", "English"),
    "PL": ("Polish", "English"),
    "RU": ("Russian", "English"),
}


def resolve_top_languages(country_code, fallback_lang="English"):
    """Return the top 1-2 most-used search languages for `country_code`."""
    cc = (country_code or "").strip().upper()
    if cc in COUNTRY_TOP_LANGUAGES:
        return COUNTRY_TOP_LANGUAGES[cc]
    if fallback_lang and fallback_lang.lower() != "english":
        return (fallback_lang, "English")
    return ("English",)


def fetch_trending_topics(geo, count=20, logger=None):
    """Fetch live trending search topics for `geo` from Google Trends RSS."""
    geo = (geo or "US").strip().upper()
    url = f"https://trends.google.com/trending/rss?geo={geo}"
    topics = []

    try:
        resp = requests.get(
            url, timeout=15, headers={"User-Agent": "Mozilla/5.0"}
        )
        if resp.status_code == 200 and resp.text:
            root = ET.fromstring(resp.text)
            for item in root.findall("./channel/item"):
                title_el = item.find("title")
                if title_el is not None and title_el.text:
                    t = title_el.text.strip()
                    if t:
                        topics.append(t)
    except Exception as e:
        if logger:
            logger(f"[WARNING] Could not fetch trends for {geo}: {e}")

    unique = list(dict.fromkeys(topics))
    if unique and logger:
        logger(f"Loaded {len(unique)} live trending topics for region '{geo}'.")
    if len(unique) > count:
        return random.sample(unique, count)
    random.shuffle(unique)
    return unique
