"""Next.js RSC (`__next_f`) payload parser for Microsoft Rewards dashboards.

Extracts structured Rewards offers (keyed by stable `offer_id` rather than
fragile localized titles or DOM XPaths) and balance metadata from either raw
page HTML (`page_source`) or a live browser session (`driver.execute_script`).
Engine-agnostic: works identically on Selenium and Patchright sessions.
"""

import json
import re

_NEXT_F_PUSH_RE = re.compile(
    r'self\.__next_f\.push\(\s*\[\s*\d+\s*,\s*("(?:[^"\\]|\\.)*")\s*\]\s*\)',
    re.DOTALL,
)


def _iter_dicts(obj):
    """Yield every dict nested inside `obj` (iterative to avoid recursion limits)."""
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            yield cur
            for v in cur.values():
                if isinstance(v, (dict, list)):
                    stack.append(v)
        elif isinstance(cur, list):
            for item in cur:
                if isinstance(item, (dict, list)):
                    stack.append(item)


def _extract_json_objects(text):
    """Best-effort extraction of top-level JSON objects/arrays from RSC lines."""
    decoder = json.JSONDecoder()
    results = []
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        # RSC wire lines look like `1a:{"key":...}` or `3:["$",...]`
        colon = line.find(":")
        candidate = line[colon + 1 :].strip() if 0 < colon <= 8 else line
        if not candidate or candidate[0] not in "{[":
            continue
        try:
            parsed, _ = decoder.raw_decode(candidate)
            results.append(parsed)
        except ValueError:
            continue
    return results


def parse_rsc_from_html(html):
    """
    Parse embedded Next.js `__next_f` payloads from `html`.

    Returns:
        dict: {
            "offers": list[dict],   # deduplicated by offer_id
            "balance": int | None,
            "chunks_found": int,
        }
    """
    if not html:
        return {"offers": [], "balance": None, "chunks_found": 0}

    chunks = []
    for match in _NEXT_F_PUSH_RE.finditer(html):
        try:
            decoded = json.loads(match.group(1))
            if isinstance(decoded, str):
                chunks.append(decoded)
        except (ValueError, TypeError):
            continue

    offers_by_id = {}
    balance = None

    for chunk in chunks:
        for parsed in _extract_json_objects(chunk):
            for node in _iter_dicts(parsed):
                # Balance fields used across Rewards RSC payloads
                if balance is None:
                    for bkey in ("availablePoints", "pointsBalance", "userPoints"):
                        val = node.get(bkey)
                        if isinstance(val, int) and val >= 0:
                            balance = val
                            break

                # Offer / activity cards carry offerId or name + pointProgressMax
                offer_id = node.get("offerId") or (
                    node.get("name")
                    if ("pointProgressMax" in node or "promotionType" in node)
                    else None
                )
                if not isinstance(offer_id, str) or not offer_id.strip():
                    continue
                oid = offer_id.strip()
                if oid in offers_by_id:
                    continue

                offers_by_id[oid] = {
                    "offer_id": oid,
                    "title": str(node.get("title") or node.get("description") or "").strip(),
                    "points": int(node.get("pointProgress") or 0),
                    "points_max": int(node.get("pointProgressMax") or 0),
                    "complete": bool(node.get("complete", False)),
                    "locked": bool(node.get("isLocked", False)),
                    "destination_url": str(node.get("destinationUrl") or "").strip(),
                    "promotion_type": str(node.get("promotionType") or "").strip(),
                }

    return {
        "offers": list(offers_by_id.values()),
        "balance": balance,
        "chunks_found": len(chunks),
    }


def extract_rsc_offers(driver):
    """
    Read and parse Next.js RSC offers from an active Selenium or Patchright
    session currently on the Rewards dashboard.
    """
    if driver is None:
        return {"offers": [], "balance": None, "chunks_found": 0}
    try:
        html = driver.page_source
    except Exception:
        html = ""
    return parse_rsc_from_html(html)


def find_offers_by_id_substring(rsc_data, substring, only_incomplete=True):
    """
    Filter parsed RSC offers whose `offer_id` contains `substring`
    (case-insensitive), e.g. `"RewardsApp"` for the weekly app quest.
    """
    needle = str(substring or "").strip().lower()
    if not needle:
        return []
    out = []
    for offer in (rsc_data or {}).get("offers") or []:
        oid = str(offer.get("offer_id") or "").lower()
        if needle not in oid:
            continue
        if only_incomplete and offer.get("complete"):
            continue
        out.append(offer)
    return out
