"""Fast Microsoft Rewards daily search quota auto-detection."""

import math
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from .config import edge_profile_path
from .accounts import AccountMetaManager
from .emulator import DriverManager


PROBE_JS = r"""
var cb = arguments[arguments.length - 1];
(async function () {
  var out = { pc: null, mobile: null, unified: null, source: null, url: location.href, login: false };
  if (/login\.(live|microsoftonline)\.com/i.test(location.hostname)) {
    out.login = true;
    cb(out); return;
  }
  var isValidCap = function (mx) {
    return isFinite(mx) && mx >= 15 && mx <= 600;
  };
  var sumBucket = function (arr) {
    if (!Array.isArray(arr) || !arr.length) return null;
    var cur = 0, mx = 0, pps = 0;
    for (var i = 0; i < arr.length; i++) {
      cur += Number(arr[i].pointProgress || 0);
      mx += Number(arr[i].pointProgressMax || 0);
      if (!pps) {
        var desc = String(arr[i].description || (arr[i].attributes && arr[i].attributes.description) || '');
        var pm = desc.match(/(\d+)\s*points?\s*per\s*search/i);
        if (pm) pps = parseInt(pm[1], 10);
      }
    }
    return isValidCap(mx) ? { cur: cur, max: mx, pps: pps || null } : null;
  };
  var findValidPair = function (text, re) {
    var m;
    while ((m = re.exec(text)) !== null) {
      var c = parseInt(m[1], 10);
      var mx = parseInt(m[2], 10);
      if (isValidCap(mx)) return { cur: c, max: mx };
    }
    return null;
  };

  // 1. Official JSON endpoints (same-origin to avoid CORS)
  try {
    var apiUrl = location.hostname === 'rewards.bing.com'
      ? 'https://rewards.bing.com/api/getuserinfo?type=1'
      : 'https://www.bing.com/rewards/panelflyout/getuserinfo';
    var r = await fetch(apiUrl, { credentials: 'include', cache: 'no-store' });
    out.api_status = r.status;
    if (r.ok) {
      var j = await r.json();
      var c = (j && j.flyoutResult && j.flyoutResult.userStatus && j.flyoutResult.userStatus.counters)
           || (j && j.dashboard && j.dashboard.userStatus && j.dashboard.userStatus.counters)
           || (j && j.userStatus && j.userStatus.counters);
      if (c) {
        var pc = sumBucket(c.PCSearch || c.pcSearch);
        var mob = sumBucket(c.MobileSearch || c.mobileSearch);
        if (pc || mob) {
          out.pc = pc; out.mobile = mob; out.source = 'getuserinfo';
          cb(out); return;
        }
      }
    }
  } catch (e) {}

  // 2. window.dashboard (legacy Rewards)
  try {
    if (window.dashboard && window.dashboard.userStatus && window.dashboard.userStatus.counters) {
      var wc = window.dashboard.userStatus.counters;
      var wpc = sumBucket(wc.pcSearch);
      var wmob = sumBucket(wc.mobileSearch);
      if (wpc || wmob) {
        out.pc = wpc; out.mobile = wmob; out.source = 'window_dashboard';
        cb(out); return;
      }
    }
  } catch (e) {}

  // 3. Rendered DOM text (English + Arabic), strictly requiring max >= 15 pts
  try {
    var body = document.body ? (document.body.innerText || '') : '';
    var pcObj = findValidPair(body, /(?:PC\s*search|البحث\s*على\s*الكمبيوتر|بحث\s*الكمبيوتر)[\s\S]{0,80}?(\d+)\s*\/\s*(\d+)/gi);
    var mobObj = findValidPair(body, /(?:Mobile\s*search|البحث\s*على\s*(?:الهاتف|الجوال)|بحث\s*(?:الهاتف|الجوال))[\s\S]{0,80}?(\d+)\s*\/\s*(\d+)/gi);
    if (pcObj || mobObj) {
      out.pc = pcObj;
      out.mobile = mobObj;
      out.source = 'dom_text';
      cb(out); return;
    }
    var uniObj = findValidPair(body, /(?:Bing\s*search|Search\s*to\s*earn|البحث\s*على\s*Bing|ابحث\s*لتكسب)[\s\S]{0,80}?(\d+)\s*\/\s*(\d+)/gi);
    if (uniObj) {
      out.unified = uniObj;
      out.source = 'dom_unified';
      cb(out); return;
    }

    // 4. Next.js RSC payload / HTML JSON
    var blob = '';
    if (window.__next_f) {
      var parts = [];
      for (var k = 0; k < window.__next_f.length; k++) {
        var e = window.__next_f[k];
        if (Array.isArray(e) && typeof e[1] === 'string') parts.push(e[1]);
        else if (typeof e === 'string') parts.push(e);
      }
      blob = parts.join('');
    }
    if (!blob) blob = document.documentElement ? (document.documentElement.innerHTML || '') : '';
    var normBlob = blob.replace(/\\"/g, '"');
    var pcPay = findValidPair(normBlob, /"pcSearch"\s*:\s*\[[^\]]*?"pointProgress"\s*:\s*(\d+)[^\]]*?"pointProgressMax"\s*:\s*(\d+)/gi);
    var mobPay = findValidPair(normBlob, /"mobileSearch"\s*:\s*\[[^\]]*?"pointProgress"\s*:\s*(\d+)[^\]]*?"pointProgressMax"\s*:\s*(\d+)/gi);
    if (pcPay || mobPay) {
      out.pc = pcPay;
      out.mobile = mobPay;
      out.source = 'payload_counters';
      cb(out); return;
    }
    var rMax = normBlob.match(/"searchPoints"[^}]*?"max"\s*:\s*(\d+)/i) || normBlob.match(/"dailySearchCap"\s*:\s*(\d+)/i);
    var rCur = normBlob.match(/"searchPoints"[^}]*?"current"\s*:\s*(\d+)/i);
    if (rMax && isValidCap(parseInt(rMax[1], 10))) {
      out.unified = { cur: rCur ? parseInt(rCur[1], 10) : 0, max: parseInt(rMax[1], 10) };
      out.source = 'next_f';
    }
  } catch (e) {}
  cb(out);
})();
"""

PROBE_URLS = (
    "https://www.bing.com/rewardsapp/bepflyoutpage?style=chromeextension",
    "https://rewards.bing.com/pointsbreakdown",
    "https://rewards.bing.com/dashboard",
    "https://rewards.bing.com/earn",
)


def _pts_per_search(mx):
    if mx in (50, 100, 150, 250):
        return 5
    if mx in (30, 60, 90, 120):
        return 3
    if mx > 0 and mx % 5 == 0 and mx % 3 != 0:
        return 5
    return 3


def _daily_limit_for(bucket):
    if not bucket or not bucket.get("max"):
        return 0
    mx = int(bucket["max"])
    if mx < 15 or mx > 600:
        return 0
    pps = int(bucket.get("pps") or 0)
    if pps <= 0 or pps > 20:
        pps = _pts_per_search(mx)
    return max(1, math.ceil(mx / pps))


def _smart_probe_url(driver, url, max_wait=3.5):
    """Navigate to `url` and poll PROBE_JS as soon as DOM is interactive/complete."""
    driver.get(url)
    deadline = time.monotonic() + max_wait
    res = {}
    # Give the page a brief moment to settle, then poll without wasting 5s blindly.
    time.sleep(0.7)
    while True:
        try:
            ready = driver.execute_script("return document.readyState;")
        except Exception:
            ready = "complete"
        res = driver.execute_async_script(PROBE_JS) or {}
        if res.get("login") or res.get("pc") or res.get("mobile") or res.get("unified"):
            return res
        # If API explicitly returned 200 without counters and DOM is complete, no need to keep waiting here.
        if ready == "complete" and time.monotonic() >= deadline - 1.2:
            return res
        if time.monotonic() >= deadline:
            return res
        time.sleep(0.6)


def _detect_single_unlocked(api, aid, label=None):
    """Run quota detection for a single account without acquiring api._balance_lock."""
    meta = AccountMetaManager(aid)
    if not meta.is_first_setup_done():
        return {"ok": False, "error": "Complete First Setup first."}

    prefix = f"[{label}] " if label else ""
    driver = None
    try:
        dm = DriverManager(
            profile_path=edge_profile_path(aid),
            hide_browser=True,
            logger=api.log,
        )
        driver = dm.setup_driver(headless=True, mobile=False)
        driver.set_script_timeout(15)

        res = {}
        saw_login = False
        for idx, probe_url in enumerate(PROBE_URLS):
            wait_budget = 3.2 if idx == 0 else 2.5
            res = _smart_probe_url(driver, probe_url, max_wait=wait_budget)
            if res.get("login"):
                saw_login = True
                # Early exit: unauthenticated profile will redirect on every Rewards URL.
                break
            if res.get("pc") or res.get("mobile") or res.get("unified"):
                break

        def _save_for_account(pc_val, mob_val):
            cur_counts = meta.get_queries_counts(
                default_pc=api.global_settings.get_queries_pc(),
                default_mobile=api.global_settings.get_queries_mobile(),
                default_visual=1,
            )
            vis_val = int(cur_counts.get("queries_visual", 1))
            meta.set_queries_counts(pc_val, mob_val, vis_val)
            if api.account_meta is not None and aid == api.account_manager.current_id():
                api.account_meta.set_queries_counts(pc_val, mob_val, vis_val)

        if res.get("pc") or res.get("mobile"):
            pc_b = res.get("pc")
            mob_b = res.get("mobile")
            pc_q = _daily_limit_for(pc_b)
            mob_q = _daily_limit_for(mob_b)
            if pc_q > 0 or mob_q > 0:
                _save_for_account(pc_q, mob_q)
                pc_info = (
                    f"{pc_q} ({pc_b['max']} pts)"
                    if pc_b and pc_b.get("max")
                    else str(pc_q)
                )
                mob_info = (
                    f"{mob_q} ({mob_b['max']} pts)"
                    if mob_b and mob_b.get("max")
                    else str(mob_q)
                )
                detail = f"PC={pc_info}, Mobile={mob_info}"
                api.log(f"{prefix}Auto-detected daily limits ({res.get('source')}): {detail}.")
                return {"ok": True, "pc": pc_q, "mobile": mob_q, "detail": detail, "raw": res}

        if res.get("unified"):
            u = res["unified"]
            mx = int(u.get("max") or 0)
            cur = int(u.get("cur") or 0)
            pc_q = _daily_limit_for(u)
            if pc_q > 0:
                _save_for_account(pc_q, 0)
                detail = f"PC={pc_q} ({mx} pts), Mobile=0"
                api.log(
                    f"{prefix}Auto-detected unified daily search limit ({cur}/{mx} pts via {res.get('source')}): "
                    f"{detail}."
                )
                return {"ok": True, "pc": pc_q, "mobile": 0, "detail": detail, "raw": res}

        if saw_login:
            api.log(f"[WARNING] {prefix}This profile is not signed in to Microsoft Rewards.")
            return {"ok": False, "error": "Sign in to Microsoft Rewards in this profile first."}

        api.log(
            f"[WARNING] {prefix}Could not read search limits from Rewards page "
            f"(url={res.get('url', '?')}, api={res.get('api_status', '?')})."
        )
        return {"ok": False, "error": "Could not detect search limits."}
    except Exception as e:
        api.log(f"[WARNING] {prefix}Auto-detect failed: {e}")
        return {"ok": False, "error": str(e)}
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass


def detect_account_quotas(api, account_id=None):
    """Detect daily PC & Mobile search limits for a single account."""
    if api._run_lock.locked():
        return {"ok": False, "error": "Bot is currently running."}

    aid = account_id or api.account_manager.current_id()
    if not aid:
        return {"ok": False, "error": "No account selected."}

    api.log("Auto-detecting daily PC & Mobile search limits from Microsoft Rewards...")
    with api._balance_lock:
        return _detect_single_unlocked(api, aid)


def detect_all_accounts_quotas(api, max_workers=2):
    """
    Auto-detect and save daily PC & Mobile search limits for every ready
    account in parallel (up to `max_workers` headless Edge instances at once,
    each on its own isolated Edge profile), without changing the active UI account.
    """
    if api._run_lock.locked():
        return {"ok": False, "error": "Bot is currently running."}

    accounts = api.account_manager.list() or []
    ready = []
    for acc in accounts:
        aid = acc.get("id")
        if aid and AccountMetaManager(aid).is_first_setup_done():
            ready.append(acc)

    if not ready:
        return {"ok": False, "error": "No ready accounts found. Finish setup first."}

    current_id = api.account_manager.current_id()
    total = len(ready)
    workers = max(1, min(int(max_workers or 2), total))
    api.log(
        f"Auto-detecting daily search limits for all {total} ready profile(s) "
        f"({workers} parallel worker{'s' if workers > 1 else ''})..."
    )

    results_by_id = {}
    with api._balance_lock:
        if workers == 1:
            acc = ready[0]
            aid = acc["id"]
            label = acc.get("label") or aid
            r = _detect_single_unlocked(api, aid, label=label) or {}
            results_by_id[aid] = (label, r)
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                future_map = {}
                for acc in ready:
                    aid = acc["id"]
                    label = acc.get("label") or aid
                    fut = pool.submit(_detect_single_unlocked, api, aid, label)
                    future_map[fut] = (aid, label)

                for fut in as_completed(future_map):
                    aid, label = future_map[fut]
                    try:
                        r = fut.result() or {}
                    except Exception as e:
                        api.log(f"[WARNING] [{label}] Auto-detect error: {e}")
                        r = {"ok": False, "error": str(e)}
                    results_by_id[aid] = (label, r)

    updated = 0
    results = []
    current_res = None
    for acc in ready:
        aid = acc["id"]
        label, r = results_by_id.get(aid, (acc.get("label") or aid, {}))
        ok = bool(r.get("ok"))
        if ok:
            updated += 1
        entry = {
            "id": aid,
            "label": label,
            "ok": ok,
            "pc": r.get("pc"),
            "mobile": r.get("mobile"),
            "detail": r.get("detail"),
            "error": r.get("error"),
        }
        results.append(entry)
        if aid == current_id and ok:
            current_res = entry

    api.log(f"Auto-detect finished: updated {updated}/{total} profile(s).")
    if updated == 0:
        return {
            "ok": False,
            "updated": 0,
            "total": total,
            "results": results,
            "error": "Could not detect search limits for any profile.",
        }
    return {
        "ok": True,
        "updated": updated,
        "total": total,
        "results": results,
        "current": current_res,
    }
