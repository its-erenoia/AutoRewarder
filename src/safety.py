"""Anti-detection & runtime safety primitives for AutoRewarder.

Provides:
- GlobalRunLock: cross-process mutex preventing two accounts from running
  simultaneously across GUI, CLI, and OS Task Scheduler invocations.
- AccountBehaviorProfile: deterministic per-account behavioral seed (derived
  from meta.json) that personalizes search delays, coffee-break rhythm,
  inter-account stagger, and task pacing so no two accounts share a signature.
- detect_captcha: fast, low-false-positive detector for Bing / Microsoft
  verification challenges (Arkose/FunCaptcha, reCAPTCHA, hCaptcha, Turnstile,
  HIP/Abuse interstitials) so the bot halts immediately instead of hammering.
"""

import ctypes
import hashlib
import json
import os
import random
import secrets
import time
from datetime import date

from .config import APP_DIR

GLOBAL_RUN_LOCK_PATH = os.path.join(APP_DIR, "run.lock")

# Known challenge / abuse / CAPTCHA URL tokens (matched against lowercase URL).
_CAPTCHA_URL_PATTERNS = (
    "arkoselabs",
    "funcaptcha",
    "/abuse",
    "/proofs/verify",
    "/hip/verify",
    "/turing/captcha",
    "/challenge",
    "/recaptcha",
    "hcaptcha",
    "turnstile",
)

# JS snippet that inspects iframes, known challenge containers, and short
# interstitial body text without triggering on normal Bing SERPs (#b_results).
_CAPTCHA_DOM_CHECK_JS = r"""
(() => {
    const selectors = [
        'iframe[src*="arkoselabs"]',
        'iframe[src*="funcaptcha"]',
        'iframe[src*="recaptcha"]',
        'iframe[src*="hcaptcha"]',
        'iframe[src*="turnstile"]',
        '#enforcementFrame',
        '#hipEnforcementForm',
        '#wlspispHipChallengeContainer',
        '#b_captcha',
        '.b_captcha',
        '[data-testid="captcha-container"]',
        'form[action*="hip/verify"]'
    ];
    for (const sel of selectors) {
        try {
            const el = document.querySelector(sel);
            if (el) {
                return 'dom:' + sel;
            }
        } catch (e) {}
    }

    // Only check body text when normal Bing search results are NOT present,
    // so searching for a query that mentions "captcha" never false-positives.
    const hasSerp = !!document.querySelector('#b_results, #sb_form_q[value]');
    if (!hasSerp) {
        const title = (document.title || '').toLowerCase();
        const bodyText = ((document.body && document.body.innerText) || '').toLowerCase().slice(0, 2500);
        const phrases = [
            'verify you are human',
            'verify that you are human',
            'prove you are human',
            'prove you\'re not a robot',
            'solve this puzzle',
            'complete the puzzle',
            'unusual traffic from your',
            'help us beat the robots',
            'confirm you\'re human',
            'security challenge'
        ];
        for (const p of phrases) {
            if (title.includes(p) || bodyText.includes(p)) {
                return 'text:' + p;
            }
        }
    }
    return '';
})();
"""


def _is_pid_alive(pid):
    """Return True if a process with `pid` is currently running."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False

    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            # ERROR_ACCESS_DENIED (5) means process exists under another privilege
            return ctypes.get_last_error() == 5
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return True
        finally:
            kernel32.CloseHandle(handle)
    else:
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False


class GlobalRunLock:
    """Cross-process exclusive lock ensuring only one account runs at a time."""

    def __init__(self, lock_path=GLOBAL_RUN_LOCK_PATH, stale_after=6 * 3600):
        self.lock_path = lock_path
        self.stale_after = float(stale_after)
        self._held = False

    def _read_holder(self):
        try:
            with open(self.lock_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return {}

    def _is_stale(self):
        try:
            age = time.time() - os.path.getmtime(self.lock_path)
            if age > self.stale_after:
                return True
        except OSError:
            return True

        holder = self._read_holder()
        pid = holder.get("pid")
        if pid is not None and not _is_pid_alive(pid):
            return True
        return False

    def acquire(self, account_id=""):
        """
        Attempt a non-blocking acquire of the global run lock.

        Returns:
            tuple[bool, str]: (acquired, holder_info_message)
        """
        parent = os.path.dirname(os.path.abspath(self.lock_path))
        if parent:
            os.makedirs(parent, exist_ok=True)

        payload = json.dumps(
            {
                "pid": os.getpid(),
                "account_id": str(account_id or ""),
                "started_at": time.time(),
            }
        ).encode("utf-8")

        for _ in range(2):
            try:
                fd = os.open(
                    self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY
                )
                try:
                    os.write(fd, payload)
                finally:
                    os.close(fd)
                self._held = True
                return True, ""
            except FileExistsError:
                if self._is_stale():
                    try:
                        os.remove(self.lock_path)
                        continue
                    except OSError:
                        pass
                holder = self._read_holder()
                holder_pid = holder.get("pid", "unknown")
                holder_acc = holder.get("account_id", "")
                detail = f"PID {holder_pid}" + (
                    f" (account {holder_acc})" if holder_acc else ""
                )
                return False, f"Another AutoRewarder run is already active: {detail}"
            except OSError as exc:
                return False, f"Could not acquire global run lock: {exc}"

        return False, "Another AutoRewarder run is already active."

    def release(self):
        """Release the global run lock if held by this instance."""
        if not self._held:
            return
        self._held = False
        try:
            holder = self._read_holder()
            if not holder or holder.get("pid") == os.getpid():
                os.remove(self.lock_path)
        except OSError:
            pass

    def __enter__(self):
        acquired, msg = self.acquire()
        if not acquired:
            raise RuntimeError(msg)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.release()
        return False


def generate_behavior_seed():
    """Return a fresh cryptographically random 63-bit integer seed."""
    return secrets.randbits(63) or 1


class AccountBehaviorProfile:
    """
    Per-account behavioral fingerprint derived from a persistent random seed.

    Two accounts running on the same machine receive distinct delay envelopes,
    coffee-break cadences, inter-account stagger intervals, and jittered waits
    so they never emit identical timing patterns.
    """

    def __init__(self, seed, account_id="", day_key=None):
        self.seed = int(seed) if seed else generate_behavior_seed()
        self.account_id = str(account_id or "")
        self.day_key = str(day_key or date.today().isoformat())

        # Permanent per-account RNG (consistent persona across days).
        acct_digest = hashlib.sha256(
            f"acct:{self.seed}:{self.account_id}".encode("utf-8")
        ).digest()
        self._acct_rng = random.Random(int.from_bytes(acct_digest[:8], "big"))

        # Daily RNG (adds subtle day-to-day drift on top of the persona).
        day_digest = hashlib.sha256(
            f"day:{self.seed}:{self.account_id}:{self.day_key}".encode("utf-8")
        ).digest()
        self._day_rng = random.Random(int.from_bytes(day_digest[:8], "big"))

        # Live runtime RNG seeded from day_digest + system entropy so individual
        # sleeps are never identical constants.
        self._live_rng = random.Random(
            int.from_bytes(day_digest[8:16], "big") ^ secrets.randbits(32)
        )

        # Persona traits:
        # Pace factor: some accounts browse ~12% faster, others ~22% slower.
        self.pace_factor = self._acct_rng.uniform(0.88, 1.22)
        # Daily drift: +-8% variation from day to day.
        self.daily_drift = self._day_rng.uniform(0.92, 1.08)
        # Coffee-break cadence bounds unique to this account.
        cb_low = self._acct_rng.randint(4, 7)
        cb_high = cb_low + self._acct_rng.randint(4, 7)
        self.coffee_break_range = (cb_low, cb_high)

    def scale_delay_range(self, delay_range):
        """Return a personalized (min_s, max_s) search delay tuple."""
        lo, hi = float(delay_range[0]), float(delay_range[1])
        if hi < lo:
            lo, hi = hi, lo
        factor = self.pace_factor * self.daily_drift
        new_lo = max(2.0, round(lo * factor, 2))
        new_hi = max(new_lo + 1.5, round(hi * factor, 2))
        return (new_lo, new_hi)

    def next_coffee_break(self):
        """Return how many searches until the next coffee break."""
        return self._live_rng.randint(*self.coffee_break_range)

    def jitter(self, low, high):
        """Return a non-constant float delay inside [low, high] scaled by persona."""
        lo = max(0.25, float(low) * self.pace_factor)
        hi = max(lo + 0.25, float(high) * self.pace_factor)
        return self._live_rng.uniform(lo, hi)

    def stagger_seconds(self, min_seconds=60.0, max_seconds=120.0):
        """Return a randomized inter-account cooldown interval (seconds)."""
        lo = max(10.0, float(min_seconds))
        hi = max(lo + 5.0, float(max_seconds))
        return round(self._live_rng.uniform(lo, hi), 1)

    def choose_phase_order(self, pc_count, mobile_count):
        """
        Return the phase execution order for this day as a list of
        `("pc", pc_count)` / `("mobile", mobile_count)` tuples.

        When both PC and Mobile have work, varies the order across accounts/days
        using the daily seed (~70% PC-first, ~30% Mobile-first) so not every
        account follows the exact same sequence every morning.
        """
        phases = []
        if pc_count > 0:
            phases.append(("pc", pc_count))
        if mobile_count > 0:
            phases.append(("mobile", mobile_count))
        if len(phases) == 2 and self._day_rng.random() < 0.30:
            phases.reverse()
        return phases


def detect_captcha(driver):
    """
    Check if the active Selenium WebDriver page is showing a CAPTCHA or
    Microsoft security/abuse verification challenge.

    Returns:
        tuple[bool, str]: (True, reason) if a challenge is detected,
        otherwise (False, "").
    """
    if driver is None:
        return False, ""

    try:
        current_url = (driver.current_url or "").lower()
    except Exception:
        current_url = ""

    for pattern in _CAPTCHA_URL_PATTERNS:
        if pattern in current_url:
            return True, f"url:{pattern}"

    try:
        hit = driver.execute_script(_CAPTCHA_DOM_CHECK_JS)
        if hit:
            return True, str(hit)
    except Exception:
        pass

    return False, ""
