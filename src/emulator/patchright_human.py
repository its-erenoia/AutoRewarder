"""Human-like mouse, touch, scroll, and typing helpers for Patchright pages.

Uses cubic Bezier trajectories for pointer movement (`page.mouse`), variable
per-keystroke cadence (`page.keyboard`), and native Playwright clicks so React
Aria buttons (`data-react-aria-pressable="true"`) fire real pointer events.
"""

import math
import random
import time


def _cubic_bezier(p0, p1, p2, p3, t):
    """Evaluate a cubic Bezier curve at parameter `t` in [0, 1]."""
    u = 1.0 - t
    x = (
        (u ** 3) * p0[0]
        + 3 * (u ** 2) * t * p1[0]
        + 3 * u * (t ** 2) * p2[0]
        + (t ** 3) * p3[0]
    )
    y = (
        (u ** 3) * p0[1]
        + 3 * (u ** 2) * t * p1[1]
        + 3 * u * (t ** 2) * p2[1]
        + (t ** 3) * p3[1]
    )
    return x, y


class PatchrightHumanBehavior:
    """
    Human-like interaction wrapper for a Patchright `Page` (or `PatchrightSession`).

    Tracks cursor position across moves so each pointer trajectory starts from
    where the mouse actually stopped last rather than teleporting.
    """

    def __init__(self, session_or_page, mobile=False, behavior_profile=None):
        self._target = session_or_page
        self.mobile = bool(mobile)
        self.behavior_profile = behavior_profile
        self._cursor = (
            random.uniform(120.0, 320.0),
            random.uniform(120.0, 320.0),
        )

    @property
    def page(self):
        if getattr(self._target, "engine", None) == "patchright":
            return self._target.page
        return self._target

    def _sleep(self, low, high, stop_event=None):
        if self.behavior_profile is not None:
            dur = self.behavior_profile.jitter(low, high)
        else:
            dur = random.uniform(low, high)
        if stop_event is not None:
            return not stop_event.wait(dur)
        time.sleep(dur)
        return True

    def move_to(self, x, y, steps=None):
        """Move the mouse along a natural curved Bezier path to `(x, y)`."""
        if self.mobile:
            self._cursor = (float(x), float(y))
            return

        start = self._cursor
        end = (float(x), float(y))
        dist = math.hypot(end[0] - start[0], end[1] - start[1])
        if steps is None:
            steps = max(10, min(36, int(dist / 22) + random.randint(6, 12)))

        # Two randomized control points to create a gentle human arc.
        spread = max(18.0, min(140.0, dist * 0.25))
        p1 = (
            start[0] + (end[0] - start[0]) * random.uniform(0.2, 0.45)
            + random.uniform(-spread, spread),
            start[1] + (end[1] - start[1]) * random.uniform(0.2, 0.45)
            + random.uniform(-spread, spread),
        )
        p2 = (
            start[0] + (end[0] - start[0]) * random.uniform(0.55, 0.85)
            + random.uniform(-spread, spread),
            start[1] + (end[1] - start[1]) * random.uniform(0.55, 0.85)
            + random.uniform(-spread, spread),
        )

        mouse = self.page.mouse
        for step in range(1, steps + 1):
            # Ease-in-out timing curve (slow start, brisk middle, careful settle).
            raw_t = step / float(steps)
            eased_t = raw_t * raw_t * (3.0 - 2.0 * raw_t)
            cx, cy = _cubic_bezier(start, p1, p2, end, eased_t)
            mouse.move(cx, cy)
            time.sleep(random.uniform(0.004, 0.016))

        self._cursor = end

    def click_locator(self, locator, timeout=10000, scroll_into_view=True):
        """Optionally scroll into view, move naturally to element, and click."""
        if scroll_into_view:
            locator.scroll_into_view_if_needed(timeout=timeout)
        box = locator.bounding_box(timeout=timeout)
        if not box:
            locator.click(timeout=timeout)
            return

        # Aim slightly off exact center for realism.
        tx = box["x"] + box["width"] * random.uniform(0.32, 0.68)
        ty = box["y"] + box["height"] * random.uniform(0.32, 0.68)

        if self.mobile:
            try:
                self.page.touchscreen.tap(tx, ty)
            except Exception:
                locator.click(timeout=timeout)
        else:
            self.move_to(tx, ty)
            time.sleep(random.uniform(0.04, 0.14))
            self.page.mouse.down()
            time.sleep(random.uniform(0.03, 0.11))
            self.page.mouse.up()

    def click_element(self, elem, timeout=10000, scroll_into_view=True):
        """Accept either a Patchright Locator or a PatchrightElement and click naturally."""
        loc = elem.locator if hasattr(elem, "locator") else elem
        return self.click_locator(
            loc, timeout=timeout, scroll_into_view=scroll_into_view
        )

    def type_text(self, text, press_enter=False):
        """Type text with realistic per-character cadence and occasional pauses."""
        kb = self.page.keyboard
        for idx, ch in enumerate(str(text)):
            kb.type(ch, delay=0)
            base = random.uniform(0.045, 0.145)
            if ch == " ":
                base += random.uniform(0.03, 0.12)
            elif idx > 0 and idx % random.randint(5, 9) == 0:
                base += random.uniform(0.06, 0.18)
            time.sleep(base)

        if press_enter:
            time.sleep(random.uniform(0.18, 0.45))
            kb.press("Enter")

    def _get_scroll_metrics(self):
        """Return (scroll_y, viewport_h, scroll_h) for the active page."""
        try:
            m = self.page.evaluate(
                "() => ({y: window.scrollY || window.pageYOffset || 0, "
                "vh: window.innerHeight || 0, "
                "h: Math.max(document.body ? document.body.scrollHeight : 0, "
                "document.documentElement ? document.documentElement.scrollHeight : 0)})"
            )
            if isinstance(m, dict):
                return (
                    float(m.get("y") or 0),
                    float(m.get("vh") or 0),
                    float(m.get("h") or 0),
                )
        except Exception:
            pass
        return (0.0, 0.0, 0.0)

    def _smooth_wheel(self, total_dy, stop_event=None):
        """
        Scroll by `total_dy` pixels using a realistic sequence of small
        mouse-wheel ticks (50–115px each) with ease-in/ease-out cadence,
        instead of jumping the whole distance in a single wheel event.
        """
        if abs(total_dy) < 10:
            return
        direction = 1 if total_dy > 0 else -1
        remaining = abs(float(total_dy))

        # Split into natural wheel notches; slightly smaller notches at start/end.
        ticks = []
        while remaining > 0:
            notch = random.uniform(55.0, 110.0)
            if notch > remaining:
                notch = remaining
            ticks.append(direction * round(notch))
            remaining -= notch

        if len(ticks) >= 3:
            # Ease-in first tick and ease-out last tick slightly.
            ticks[0] = int(ticks[0] * 0.7) or (direction * 35)
            ticks[-1] = int(ticks[-1] * 0.75) or (direction * 35)

        for idx, tick in enumerate(ticks):
            if stop_event is not None and stop_event.is_set():
                return
            try:
                self.page.mouse.wheel(0, tick)
            except Exception:
                try:
                    self.page.evaluate("(dy) => window.scrollBy(0, dy)", tick)
                except Exception:
                    return
            # Fast realistic wheel-notch cadence (25–75ms between ticks).
            if idx + 1 < len(ticks):
                time.sleep(random.uniform(0.025, 0.075))

    def scroll_page(self, stop_event=None):
        """
        Human-like, bottom-aware page scrolling with smooth wheel ticks.
        Never keeps scrolling down once the bottom of the page is reached.
        """
        if random.random() < 0.70:
            steps = random.randint(2, 4)
            min_dy, max_dy = 220, 480
            min_wait, max_wait = 0.6, 1.6
        else:
            steps = random.randint(3, 6)
            min_dy, max_dy = 300, 620
            min_wait, max_wait = 0.7, 1.9

        for _ in range(steps):
            if stop_event is not None and stop_event.is_set():
                return

            y, vh, h = self._get_scroll_metrics()
            remaining = max(0.0, h - (y + vh)) if h > 0 else 9999.0

            # Already at the bottom of the page: stop scrolling down immediately.
            if h > 0 and remaining <= 24.0:
                if y > 250.0 and random.random() < 0.35:
                    # Occasional natural glance back up before stopping.
                    up_dy = -random.randint(180, min(420, int(y)))
                    self._smooth_wheel(up_dy, stop_event=stop_event)
                    self._sleep(0.4, 1.1, stop_event=stop_event)
                return

            # Occasional small upward scroll mid-browse as if re-reading a result.
            if y > 350.0 and random.random() < 0.15:
                delta_y = -random.randint(120, min(260, int(y)))
            else:
                target_dy = random.randint(min_dy, max_dy)
                delta_y = int(min(target_dy, remaining)) if h > 0 else target_dy
                if delta_y < 20:
                    return

            self._smooth_wheel(delta_y, stop_event=stop_event)

            # Verify the page actually moved; if stuck (non-scrollable), stop cleanly.
            if h > 0:
                y_after, _, _ = self._get_scroll_metrics()
                if abs(y_after - y) < 5.0:
                    return

            if not self._sleep(min_wait, max_wait, stop_event=stop_event):
                return

    def random_scroll(self, stop_event=None):
        """Alias for `scroll_page`."""
        return self.scroll_page(stop_event=stop_event)
