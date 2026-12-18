"""Automatic Rewards App Weekly Quest runner via temporary CDP UA override.

Microsoft unlocks the daily step of the Rewards App weekly quest (offer_id
containing `RewardsApp`, typically +10 pts/day) only when the dashboard
request carries the desktop app's `MSRewards/Desktop/<version>` User-Agent
marker. This module:
1. Temporarily appends the marker via CDP (`Emulation.setUserAgentOverride`).
2. Loads the Rewards dashboard and inspects the embedded Next.js RSC payload
   (`rsc_parser`) for an incomplete, unlocked `RewardsApp` offer.
3. Clicks the matching step naturally (or opens its destination) and waits
   briefly for credit.
4. Always restores the original User-Agent in a `finally:` block.
"""

import random
import time

from .new_dashboard import (
    EARN_URL,
    NewDashboardDailySet,
    _QUEST_TASKS_JS,
)
from .rsc_parser import extract_rsc_offers, find_offers_by_id_substring
from ..safety import detect_captcha

REWARDS_APP_UA_MARKER = "MSRewards/Desktop/1.3.0"
DASHBOARD_URL = EARN_URL


def _set_ua(driver, user_agent):
    """Apply User-Agent override on either PatchrightSession or Selenium WebDriver."""
    if hasattr(driver, "set_user_agent_override"):
        driver.set_user_agent_override(user_agent)
    elif hasattr(driver, "execute_cdp_cmd"):
        driver.execute_cdp_cmd(
            "Emulation.setUserAgentOverride", {"userAgent": str(user_agent)}
        )


def _complete_quest_detail_page(driver, human, helper, quest_url, parent_oid, log, stop_event):
    """Open a /earn/quest/<offer_id> page and click today's unlocked step(s)."""
    driver.get(quest_url)
    helper._wait_ready(driver)
    helper._wait_for(driver, '[class*="rewardsTableAltBg"] h3, [class*="rewardsTableAltBg"] button, [class*="rewardsTableAltBg"] a', timeout=12)

    settle_in = random.uniform(1.2, 2.2)
    if stop_event is not None:
        if stop_event.wait(settle_in):
            return False
    else:
        time.sleep(settle_in)

    main_tab = driver.current_window_handle
    opened = 0

    # Pass A: standard Bing search task links inside rewardsTableAltBg.
    try:
        tasks = driver.execute_script(_QUEST_TASKS_JS) or []
    except Exception:
        tasks = []

    if isinstance(tasks, list) and tasks:
        log(f"[WEEKLY QUEST] Found {len(tasks)} actionable quest task(s) on {quest_url}.")
        for task in tasks:
            if stop_event is not None and stop_event.is_set():
                break
            dest = task.get("destination")
            ttitle = task.get("title") or "weekly task"
            if not isinstance(dest, str) or not dest.startswith("http"):
                continue
            log(f"[WEEKLY QUEST] Opening task: {ttitle}")
            anchor = helper._locate_quest_task(driver, dest)
            if anchor is not None and helper._click_anchor(
                driver, human, anchor, main_tab, stop_event, return_url=quest_url
            ):
                opened += 1
        if opened > 0:
            return True

    # Pass B: non-search clickable action links/buttons inside the quest table (e.g. Check-in / Claim / Visit).
    try:
        if getattr(driver, "engine", None) == "patchright":
            loc = driver.page.locator(
                '[class*="rewardsTableAltBg"] a[href]:not([aria-disabled="true"]):not([data-disabled="true"]), '
                '[class*="rewardsTableAltBg"] button:not([disabled]):not([aria-disabled="true"]):not([data-disabled="true"]), '
                '[class*="rewardsTableAltBg"] [role="link"]:not([aria-disabled="true"]):not([data-disabled="true"])'
            )
            cnt = loc.count()
            if cnt > 0:
                log(f"[WEEKLY QUEST] Found {cnt} enabled action control(s) inside quest table — clicking first.")
                human.click_element(loc.first)
                settle = random.uniform(3.0, 5.0)
                if stop_event is not None:
                    stop_event.wait(settle)
                else:
                    time.sleep(settle)
                return True
    except Exception as exc:
        log(f"[WARNING] Quest table button click failed: {exc}")

    # Pass C: child RSC offers on the quest detail page with a destination URL.
    detail_rsc = extract_rsc_offers(driver)
    for offer in detail_rsc.get("offers") or []:
        c_oid = offer.get("offer_id", "")
        if not c_oid or c_oid == parent_oid:
            continue
        if offer.get("complete") or offer.get("locked"):
            continue
        dest = offer.get("destination_url")
        if dest and dest.startswith("http"):
            log(f"[WEEKLY QUEST] Opening unlocked child offer: {offer.get('title') or c_oid}")
            driver.get(dest)
            settle = random.uniform(3.0, 5.0)
            if stop_event is not None:
                stop_event.wait(settle)
            else:
                time.sleep(settle)
            return True

    return False


def run_rewards_app_weekly_quest(driver, human, logger=None, stop_event=None):
    """
    Attempt today's unlocked Rewards App weekly quest step on /earn, if present.

    Microsoft unlocks the Desktop App weekly quest on the /earn page only when
    the request carries `MSRewards/Desktop/<version>` in the User-Agent.

    Returns:
        bool: True if at least one unlocked desktop-app quest step was triggered,
        False if already complete, not offered, or stopped.
    """
    log = logger or (lambda _msg: None)
    if driver is None or (stop_event is not None and stop_event.is_set()):
        return False

    if human is None or getattr(human, "driver", None) is None:
        if getattr(driver, "engine", None) == "patchright":
            from ..emulator.patchright_human import PatchrightHumanBehavior

            human = PatchrightHumanBehavior(driver, mobile=False)
        else:
            from ..emulator.human import HumanBehavior

            human = HumanBehavior(driver, show_cursor=True, mobile=False)

    try:
        orig_ua = str(driver.execute_script("return navigator.userAgent") or "").strip()
    except Exception:
        orig_ua = ""

    if not orig_ua:
        return False

    app_ua = (
        orig_ua
        if "MSRewards/Desktop/" in orig_ua
        else f"{orig_ua} {REWARDS_APP_UA_MARKER}"
    )

    try:
        _set_ua(driver, app_ua)
        driver.get(EARN_URL)

        wait_s = random.uniform(2.5, 4.5)
        if stop_event is not None:
            if stop_event.wait(wait_s):
                return False
        else:
            time.sleep(wait_s)

        captcha_hit, captcha_reason = detect_captcha(driver)
        if captcha_hit:
            log(
                f"[CAPTCHA] Security challenge detected during Weekly Quest ({captcha_reason}) — halting."
            )
            if stop_event is not None:
                stop_event.set()
            return False

        # Target ONLY the Rewards App weekly Exclusive Quest (never click
        # regular web quests on /earn).
        helper = NewDashboardDailySet(logger=log)
        try:
            helper._wait_ready(driver)
            helper._expand_all(driver)
        except Exception:
            pass

        if stop_event is not None and stop_event.is_set():
            return False

        # 1. Inspect embedded RSC offers on /earn strictly for RewardsApp offers.
        rsc = extract_rsc_offers(driver)
        candidates = find_offers_by_id_substring(
            rsc, "RewardsApp", only_incomplete=True
        )
        unlocked = [c for c in candidates if not c.get("locked")]

        # Prefer the weekly punchcard parent first if multiple RewardsApp offers exist.
        unlocked.sort(
            key=lambda c: (
                0
                if (
                    "weekly" in (c.get("offer_id") or "").lower()
                    or "pcparent" in (c.get("offer_id") or "").lower()
                    or "punchcard" in (c.get("offer_id") or "").lower()
                )
                else 1
            )
        )

        # 2. DOM fallback strictly matching the "Rewards App" Exclusive Quest card.
        if not unlocked:
            dom_url = None
            try:
                dom_url = driver.execute_script(
                    r"""
                    var links = document.querySelectorAll('a[href*="/earn/quest/"]');
                    for (var i = 0; i < links.length; i++) {
                      var a = links[i];
                      var href = (a.href || a.getAttribute('href') || '');
                      var txt = (a.textContent || '').toLowerCase();
                      if (/rewardsapp/i.test(href) || txt.indexOf('rewards app') !== -1) {
                        return href.split('?')[0].split('#')[0];
                      }
                    }
                    return '';
                    """
                )
            except Exception:
                dom_url = None

            if isinstance(dom_url, str) and "/earn/quest/" in dom_url:
                oid_from_url = dom_url.rstrip("/").split("/")[-1]
                log(f"[WEEKLY QUEST] Found Rewards App quest card in DOM: {oid_from_url}")
                if _complete_quest_detail_page(
                    driver, human, helper, dom_url, oid_from_url, log, stop_event
                ):
                    log(f"[WEEKLY QUEST] Completed step inside '{oid_from_url}'.")
                    return True
            log("[WEEKLY QUEST] No unlocked Rewards App weekly Exclusive Quest found.")
            return False

        target = unlocked[0]
        oid = target.get("offer_id", "")
        title = target.get("title") or oid
        log(f"[WEEKLY QUEST] Found unlocked Rewards App Exclusive Quest: '{title}' ({oid}).")

        # Navigate directly to /earn/quest/<offer_id> to complete today's unlocked child step.
        if "punchcard" in oid.lower() or "pcparent" in oid.lower() or not target.get("destination_url"):
            quest_url = f"{EARN_URL}/quest/{oid}"
            if _complete_quest_detail_page(
                driver, human, helper, quest_url, oid, log, stop_event
            ):
                log(f"[WEEKLY QUEST] Completed step inside '{oid}'.")
                return True

        # 2b. Direct click or destination URL fallback for single-step offers.
        clicked = False
        try:
            if getattr(driver, "engine", None) == "patchright":
                loc = driver.page.locator(
                    f'[data-offer-id*="{oid}"], a[href*="{oid}"], a:has-text("{title}"), button:has-text("{title}")'
                )
                if loc.count() > 0:
                    human.click_element(loc.first)
                    clicked = True
        except Exception:
            clicked = False

        if not clicked and target.get("destination_url"):
            try:
                driver.get(target["destination_url"])
                clicked = True
            except Exception:
                clicked = False

        if not clicked:
            return False

        settle = random.uniform(3.0, 5.0)
        if stop_event is not None:
            stop_event.wait(settle)
        else:
            time.sleep(settle)

        log(f"[WEEKLY QUEST] Completed step '{title}'.")
        return True

    except Exception as exc:
        log(f"[WARNING] Weekly Quest check skipped: {exc}")
        return False
    finally:
        # Always restore the normal desktop User-Agent before continuing.
        try:
            _set_ua(driver, orig_ua)
        except Exception:
            pass
