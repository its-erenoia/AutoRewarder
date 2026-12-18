"""
Bing Android app automation over ADB UIAutomator + Pillow WebView detection.

Handles both native Bing Home UI (via UIAutomator XML) and the embedded
Microsoft Rewards WebView (via `adb screencap` + Pillow color/cluster
detection at 540x960):
1. Ensures Bing is on its Home tab -> runs mobile search via `sa_search_box`.
2. Taps `Rewards` card on Bing Home (`glance_card_container`).
3. Scrolls down to `Streaks` -> detects/taps `Check in` gold coin.
4. Scrolls down to `Today's points` -> `Daily set` -> detects blue `+10`/`+5`
   pill buttons via Pillow and completes each card.
"""

import io
import json
import os
import random
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from datetime import date

from PIL import Image

from .emulator_manager import BING_PACKAGE, _CREATE_NO_WINDOW
from ..config import APP_DIR, JSON_FILE_PATH
from ..file_lock import update_json_locked

_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
_POINTS_PILL_RE = re.compile(r"^\+\s*(?:5|10|15|30)(?:\s*(?:pts?|نقطة|نقاط))?$", re.IGNORECASE)


def _parse_bounds(bounds_str):
    m = _BOUNDS_RE.match(bounds_str or "")
    if not m:
        return None
    return tuple(int(v) for v in m.groups())


class BingMobileRunner:
    """Drives the Bing mobile app on an Android emulator via ADB."""

    def __init__(self, emulator_manager, status_file, logger=None):
        self.emu_mgr = emulator_manager
        self.status_file = status_file
        self._logger = logger

    def _log(self, msg):
        if self._logger:
            self._logger(msg)

    # ------------------------------------------------------------------
    # Status persistence
    # ------------------------------------------------------------------

    def should_run_mobile_checkin(self):
        """Return True if mobile check-in/tasks have not been marked done today."""
        today = str(date.today())
        if not os.path.exists(self.status_file):
            return True
        try:
            with open(self.status_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data.get("last_mobile_checkin_date") != today
        except Exception:
            return True

    def mark_mobile_checkin_done(self):
        """Record today's date as completed in status.json."""
        today = str(date.today())
        update_json_locked(
            self.status_file,
            lambda data: data.update({"last_mobile_checkin_date": today}),
            logger=self._log,
        )

    # ------------------------------------------------------------------
    # ADB UI & Screenshot helpers
    # ------------------------------------------------------------------

    def _sleep(self, seconds, stop_event=None):
        if stop_event is not None:
            return stop_event.wait(seconds)
        time.sleep(seconds)
        return False

    def _dump_ui(self, emu, index):
        """Dump the current Android view hierarchy XML and return parsed ElementTree root."""
        cmds = (
            ["shell", "uiautomator", "dump", "--compressed", "/sdcard/ar_ui.xml"],
            ["shell", "uiautomator", "dump", "/sdcard/ar_ui.xml"],
        )
        for cmd in cmds:
            try:
                self.emu_mgr.run_adb(
                    emu, index, ["shell", "rm", "-f", "/sdcard/ar_ui.xml"], timeout=8
                )
                dump_res = self.emu_mgr.run_adb(emu, index, cmd, timeout=25)
                dump_out = ((dump_res.stdout or "") + " " + (dump_res.stderr or "")).lower()
                if "error" in dump_out and "dumped to" not in dump_out:
                    time.sleep(1.0)
                    continue
                res = self.emu_mgr.run_adb(
                    emu, index, ["exec-out", "cat", "/sdcard/ar_ui.xml"], timeout=15
                )
                xml_text = res.stdout or ""
                start = xml_text.find("<hierarchy")
                if start != -1:
                    try:
                        cache_xml = os.path.join(APP_DIR, "cache", "last_bing_ui.xml")
                        os.makedirs(os.path.dirname(cache_xml), exist_ok=True)
                        with open(cache_xml, "w", encoding="utf-8") as f:
                            f.write(xml_text[start:])
                    except Exception:
                        pass
                    try:
                        return ET.fromstring(xml_text[start:])
                    except ET.ParseError:
                        pass
            except Exception:
                pass
            time.sleep(1.2)
        return None

    def _capture_screenshot(self, emu, index):
        """Capture raw PNG screenshot from Android via `adb exec-out screencap -p`."""
        adb = emu.get("adb_path")
        if not adb or not os.path.isfile(adb):
            return None
        serial = self.emu_mgr.adb_serial(emu, index)
        if not serial:
            return None
        try:
            res = subprocess.run(
                [adb, "-s", serial, "exec-out", "screencap", "-p"],
                capture_output=True,
                timeout=15,
                creationflags=_CREATE_NO_WINDOW,
            )
            if res.returncode == 0 and res.stdout:
                return Image.open(io.BytesIO(res.stdout)).convert("RGB")
        except Exception:
            pass
        return None

    def _find_blue_action_buttons(self, img):
        """
        Detect Microsoft Bing Rewards blue pill buttons (`+10`, `+5`, etc.) on
        the right side of the 540x960 Rewards WebView. Returns list of (x, y).
        """
        if img is None:
            return []
        w, h = img.size
        px = img.load()
        row_hits = []
        # Scan right column where `+ 10` / `+ 5` blue pills appear
        x_start = int(w * 0.65)
        x_end = int(w * 0.90)
        for y in range(int(h * 0.22), int(h * 0.86), 4):
            xs = []
            for x in range(x_start, x_end, 4):
                r, g, b = px[x, y]
                if b > 180 and r < 60 and 50 < g < 170:
                    xs.append(x)
            if len(xs) >= 5:
                row_hits.append((sum(xs) // len(xs), y))

        if not row_hits:
            return []

        # Cluster consecutive y rows into distinct buttons
        buttons = []
        cur = [row_hits[0]]
        for pt in row_hits[1:]:
            if pt[1] - cur[-1][1] <= 35:
                cur.append(pt)
            else:
                if len(cur) >= 3:
                    ax = sum(p[0] for p in cur) // len(cur)
                    ay = sum(p[1] for p in cur) // len(cur)
                    buttons.append((ax, ay))
                cur = [pt]
        if len(cur) >= 3:
            ax = sum(p[0] for p in cur) // len(cur)
            ay = sum(p[1] for p in cur) // len(cur)
            buttons.append((ax, ay))
        return buttons

    def _find_peach_more_activity_buttons(self, img):
        """
        Detect uncompleted `More activities` peach/beige `+ 5` pill buttons
        on the right side of the Rewards WebView. Returns list of (x, y).
        """
        if img is None or self._is_rewards_loading_splash(img):
            return []
        w, h = img.size
        px = img.load()
        row_hits = []
        x_start = int(w * 0.68)
        x_end = int(w * 0.94)
        for y in range(int(h * 0.14), int(h * 0.88), 4):
            xs = []
            for x in range(x_start, x_end, 4):
                r, g, b = px[x, y]
                if r >= 225 and g >= 200 and b >= 165 and (r - b) >= 8 and (r - g) <= 35:
                    xs.append(x)
            if len(xs) >= 5:
                row_hits.append((sum(xs) // len(xs), y))

        if not row_hits:
            return []

        buttons = []
        cur = [row_hits[0]]
        for pt in row_hits[1:]:
            if pt[1] - cur[-1][1] <= 35:
                cur.append(pt)
            else:
                if len(cur) >= 3:
                    buttons.append(
                        (sum(p[0] for p in cur) // len(cur), sum(p[1] for p in cur) // len(cur))
                    )
                cur = [pt]
        if len(cur) >= 3:
            buttons.append(
                (sum(p[0] for p in cur) // len(cur), sum(p[1] for p in cur) // len(cur))
            )
        return buttons

    def _find_gold_checkin_coin(self, img):
        """
        Detect today's active uncollected Check-in coin in the top `Check in`
        streak row (ignoring completed days with checkmarks, future days, and
        the lower `Daily set` streak row).

        The active day's coin always has a vivid deep-orange outer ring around
        it on top, bottom, and diagonals (we skip pure horizontal 0°/180° where
        the inter-day connector line sits). Returns (x, y) or None if already
        claimed today.
        """
        if img is None:
            return None
        w, h = img.size
        px = img.load()
        scale = w / 540.0
        pts = []
        for y in range(int(h * 0.14), int(h * 0.84), 3):
            for x in range(int(w * 0.04), int(w * 0.96), 3):
                r, g, b = px[x, y]
                if r > 200 and 130 <= g <= 230 and b < 115:
                    pts.append((x, y))
        if len(pts) < 12:
            return None

        # Cluster into individual coin circles with bounding boxes
        cluster_dist = int(32 * scale)
        clusters = []
        used = set()
        pts.sort(key=lambda p: (p[1] // 40, p[0]))
        for i, p in enumerate(pts):
            if i in used:
                continue
            grp = [p]
            used.add(i)
            for j in range(i + 1, len(pts)):
                if (
                    j not in used
                    and abs(pts[j][0] - p[0]) <= cluster_dist
                    and abs(pts[j][1] - p[1]) <= cluster_dist
                ):
                    grp.append(pts[j])
                    used.add(j)
            if len(grp) >= 8:
                xs = [q[0] for q in grp]
                ys = [q[1] for q in grp]
                cx = sum(xs) // len(xs)
                cy = sum(ys) // len(ys)
                rad = max(12, max(max(xs) - min(xs), max(ys) - min(ys)) // 2)
                clusters.append((cx, cy, rad))

        if not clusters:
            return None

        # Group coin clusters into horizontal rows (Check in row vs Daily set row)
        rows = []
        for c in sorted(clusters, key=lambda item: item[1]):
            placed = False
            for row in rows:
                avg_y = sum(item[1] for item in row) / len(row)
                if abs(c[1] - avg_y) <= int(35 * scale):
                    row.append(c)
                    placed = True
                    break
            if not placed:
                rows.append([c])

        # Keep only real streak rows (>= 3 coins) and pick the TOP-MOST row (`Check in`)
        streak_rows = [r for r in rows if len(r) >= 3]
        if not streak_rows:
            return None
        checkin_row = sorted(streak_rows[0], key=lambda item: item[0])

        # Score each coin in the Check-in row for the active orange outer ring
        # using top, bottom, and diagonal angles ONLY (skip 0°/180° connector line).
        # Use step=1 and scan out to rad + 18*scale so thin (1-2px) anti-aliased
        # rings separated from the coin by a white gap are never skipped.
        import math as _math
        angles_deg = (35, 55, 75, 90, 105, 125, 145, 215, 235, 255, 270, 285, 305, 325)
        best = None
        best_score = 0
        for cx, cy, rad in checkin_row:
            gap_ring_hits = 0
            vivid_ring_hits = 0
            d_start = max(int(round(12 * scale)), int(round(rad + 2 * scale)))
            d_end = int(round(rad + 18 * scale))
            for deg in angles_deg:
                ang = _math.radians(deg)
                ca, sa = _math.cos(ang), _math.sin(ang)
                saw_white_gap = False
                hit_gap_ring = False
                hit_vivid_ring = False
                for d in range(d_start, d_end + 1):
                    rx = int(round(cx + d * ca))
                    ry = int(round(cy + d * sa))
                    if 0 <= rx < w and 0 <= ry < h:
                        r, g, b = px[rx, ry]
                        # Vivid solid orange outer ring
                        if r > 205 and 80 <= g <= 175 and b < 75:
                            hit_vivid_ring = True
                        # White/near-white gap between the coin and its outer ring
                        if r > 225 and g > 222 and b > 212 and (r - b) < 28:
                            saw_white_gap = True
                        # Thin anti-aliased orange/amber outer ring beyond the white gap
                        elif (
                            saw_white_gap
                            and r > 170
                            and r > g > b
                            and (r - b) >= 35
                            and (r - g) >= 15
                        ):
                            hit_gap_ring = True
                            break
                if hit_gap_ring:
                    gap_ring_hits += 1
                if hit_vivid_ring:
                    vivid_ring_hits += 1

            # Active day coin has either a clean gap-separated ring (>= 6/14 angles)
            # or a vivid solid orange ring (>= 4/14 angles).
            coin_score = max(
                gap_ring_hits if gap_ring_hits >= 6 else 0,
                vivid_ring_hits if vivid_ring_hits >= 4 else 0,
            )
            if coin_score > best_score:
                best_score = coin_score
                best = (cx, cy)

        if best_score > 0:
            return best

        # Fallback Layer (ring-agnostic): detect an uncompleted coin (no pale-yellow
        # completed halo) whose 'Day N' label underneath is highlighted warm/orange
        # (completed days have halo + orange label; future days have grey label).
        best_label_coin = None
        best_warm_px = 0
        min_warm_px = max(25, int(35 * scale * scale))
        for cx, cy, rad in checkin_row:
            halo_offsets = (
                max(13, int(round(rad + 2 * scale))),
                max(14, int(round(rad + 3 * scale))),
                max(15, int(round(rad + 4 * scale))),
                max(16, int(round(rad + 5 * scale))),
            )
            halo_hits = 0
            for d in halo_offsets:
                for dy in (-d, d):
                    ry = cy + dy
                    if 0 <= ry < h:
                        r, g, b = px[cx, ry]
                        if r > 235 and g > 215 and 155 <= b <= 205 and (r - b) >= 45:
                            halo_hits += 1
            if halo_hits >= 5:
                continue  # Already-completed day

            warm_label_px = 0
            grey_label_px = 0
            y0 = min(h, cy + int(22 * scale))
            y1 = min(h, cy + int(52 * scale))
            x0 = max(0, cx - int(24 * scale))
            x1 = min(w, cx + int(24 * scale))
            for ly in range(y0, y1):
                for lx in range(x0, x1):
                    r, g, b = px[lx, ly]
                    if r > 235 and g > 235 and b > 235:
                        continue
                    if r > 140 and (r - b) >= 40 and r > g > b:
                        warm_label_px += 1
                    elif r < 180 and abs(r - b) < 25:
                        grey_label_px += 1
            if warm_label_px >= min_warm_px and warm_label_px > grey_label_px * 2:
                if warm_label_px > best_warm_px:
                    best_warm_px = warm_label_px
                    best_label_coin = (cx, cy)

        return best_label_coin

    def _find_nodes(self, root, patterns, clickable_only=False, package_filter=BING_PACKAGE):
        """Find XML nodes matching any substring pattern in text, content-desc, or resource-id."""
        if root is None:
            return []
        matches = []
        lowered = [p.lower() for p in patterns]
        for node in root.iter("node"):
            if package_filter and node.attrib.get("package") != package_filter:
                continue
            if clickable_only and node.attrib.get("clickable") != "true":
                continue
            txt = (node.attrib.get("text") or "").strip().lower()
            desc = (node.attrib.get("content-desc") or "").strip().lower()
            rid = (node.attrib.get("resource-id") or "").strip().lower()
            combined = f"{txt} {desc} {rid}"
            if any(p in combined for p in lowered):
                bounds = _parse_bounds(node.attrib.get("bounds"))
                if bounds:
                    matches.append((node, bounds))
        return matches

    def _get_night_mode(self, emu, index):
        """Query Android UI night mode (`yes`, `no`, `auto`) via ADB; None if unsupported."""
        try:
            res = self.emu_mgr.run_adb(
                emu, index, ["shell", "cmd", "uimode", "night"], timeout=10
            )
            out = (res.stdout or "").strip().lower()
            for mode in ("yes", "no", "auto"):
                if f": {mode}" in out or out.endswith(mode):
                    return mode
        except Exception:
            pass
        return None

    def _force_light_mode(self, emu, index):
        """Force Android Light Mode via ADB (no root needed) so WebView colors stay consistent."""
        prev_mode = self._get_night_mode(emu, index)
        if prev_mode == "no":
            return prev_mode
        try:
            res = self.emu_mgr.run_adb(
                emu, index, ["shell", "cmd", "uimode", "night", "no"], timeout=10
            )
            if res.returncode == 0:
                self._log("Forced Light Mode on Android emulator for reliable button detection.")
        except Exception as e:
            self._log(f"[WARNING] Could not force Light Mode via ADB: {e}")
        return prev_mode

    def _restore_night_mode(self, emu, index, prev_mode):
        """Restore the previous Android UI night mode if we changed it."""
        if prev_mode not in ("yes", "auto"):
            return
        try:
            self.emu_mgr.run_adb(
                emu, index, ["shell", "cmd", "uimode", "night", prev_mode], timeout=10
            )
        except Exception:
            pass

    def _find_checkin_coin_uiautomator(self, root, screen_h=960):
        """Try locating an explicit clickable Check-in button via UIAutomator (ignoring static 'Check in' titles)."""
        if root is None:
            return None
        y_min = int(screen_h * 0.15)
        y_max = int(screen_h * 0.86)
        for node in root.iter("node"):
            if node.attrib.get("package") != BING_PACKAGE:
                continue
            if node.attrib.get("clickable") != "true":
                continue
            txt = (node.attrib.get("text") or "").strip().lower()
            desc = (node.attrib.get("content-desc") or "").strip().lower()
            label = f"{txt} {desc}".strip()
            if not label:
                continue
            if any(done in label for done in ("checked in", "claimed", "completed", "تم تسجيل الوصول")):
                continue
            # Ignore plain section headers like "Check in" (let visual ring detector pick the active day coin).
            if any(pat in label for pat in ("check in now", "tap to check in", "claim check", "سجل الوصول الآن")):
                bounds = _parse_bounds(node.attrib.get("bounds"))
                if bounds:
                    cx = (bounds[0] + bounds[2]) // 2
                    cy = (bounds[1] + bounds[3]) // 2
                    if y_min <= cy <= y_max:
                        return (cx, cy)
        return None

    def _find_daily_set_buttons_uiautomator(self, root, screen_w=540, screen_h=960):
        """Try locating `+10`/`+5` Daily Set buttons via UIAutomator accessibility text."""
        if root is None:
            return []
        x_min = int(screen_w * 0.50)
        y_min = int(screen_h * 0.20)
        y_max = int(screen_h * 0.88)
        found = []
        for node in root.iter("node"):
            if node.attrib.get("package") != BING_PACKAGE:
                continue
            txt = (node.attrib.get("text") or "").strip()
            desc = (node.attrib.get("content-desc") or "").strip()
            if not (_POINTS_PILL_RE.match(txt) or _POINTS_PILL_RE.match(desc)):
                continue
            bounds = _parse_bounds(node.attrib.get("bounds"))
            if not bounds:
                continue
            cx = (bounds[0] + bounds[2]) // 2
            cy = (bounds[1] + bounds[3]) // 2
            if cx >= x_min and y_min <= cy <= y_max:
                if not any(abs(cy - prev_y) <= 35 for _, prev_y in found):
                    found.append((cx, cy))
        found.sort(key=lambda p: p[1])
        return found

    def _tap_xy(self, emu, index, x, y):
        tx = int(x) + random.randint(-4, 4)
        ty = int(y) + random.randint(-4, 4)
        self.emu_mgr.run_adb(
            emu, index, ["shell", "input", "tap", str(tx), str(ty)], timeout=10
        )

    def _tap_bounds(self, emu, index, bounds):
        """Tap a slightly randomized point inside `bounds` (x1, y1, x2, y2)."""
        x1, y1, x2, y2 = bounds
        w = max(1, x2 - x1)
        h = max(1, y2 - y1)
        tx = x1 + w // 2 + random.randint(-w // 5, w // 5)
        ty = y1 + h // 2 + random.randint(-h // 5, h // 5)
        self.emu_mgr.run_adb(
            emu, index, ["shell", "input", "tap", str(tx), str(ty)], timeout=10
        )

    def _swipe_down(self, emu, index, distance=420):
        """Swipe up to scroll down on mobile screen."""
        x = random.randint(230, 310)
        y1 = random.randint(680, 740)
        y2 = max(150, y1 - distance)
        dur = random.randint(350, 550)
        self.emu_mgr.run_adb(
            emu,
            index,
            ["shell", "input", "swipe", str(x), str(y1), str(x), str(y2), str(dur)],
            timeout=10,
        )

    def _press_back(self, emu, index):
        self.emu_mgr.run_adb(emu, index, ["shell", "input", "keyevent", "4"], timeout=10)

    def _pick_random_ascii_query(self):
        """Pick a random ASCII-safe query from assets/queries.json for ADB input."""
        try:
            if os.path.isfile(JSON_FILE_PATH):
                with open(JSON_FILE_PATH, "r", encoding="utf-8") as f:
                    raw = json.load(f).get("queries", [])
                ascii_qs = [
                    re.sub(r"[^A-Za-z0-9\s\-_]", "", q).strip()
                    for q in raw
                    if isinstance(q, str)
                ]
                ascii_qs = [q for q in ascii_qs if len(q) >= 3]
                if ascii_qs:
                    return random.choice(ascii_qs)
        except Exception:
            pass
        return random.choice([
            "today news headlines",
            "best movies this year",
            "healthy breakfast ideas",
            "world football schedule",
            "tech news today",
        ])

    def _type_and_enter(self, emu, index, query):
        """Type a search query into the focused Android input box and submit."""
        cleaned = re.sub(r"[^A-Za-z0-9\s\-_]", "", query or "").strip()
        if len(cleaned) < 2:
            # `adb shell input text` only accepts ASCII; pick a fresh random
            # English query instead of repeating a single hardcoded fallback.
            cleaned = self._pick_random_ascii_query()
            self._log(f"Mobile ADB input requires ASCII — using random query: '{cleaned}'")
        encoded = cleaned.replace(" ", "%s")
        self.emu_mgr.run_adb(
            emu, index, ["shell", "input", "text", encoded], timeout=15
        )
        time.sleep(random.uniform(0.6, 1.2))
        self.emu_mgr.run_adb(
            emu, index, ["shell", "input", "keyevent", "66"], timeout=10
        )

    def _detect_checkin_modal_dismiss_point(self, img):
        """
        Detect the 'Check in successfully!' modal popup (dimmed backdrop + white
        card + wide centered blue 'Remind me tomorrow' button) and return the
        (x, y) tap point for 'No, thanks' right below the blue button, or None.
        """
        if img is None:
            return None
        w, h = img.size
        px = img.load()

        # 1. Check dimmed scrim on outer left/right margins and bright white card center
        scrim_pts = [
            (int(w * 0.05), int(h * 0.45)),
            (int(w * 0.95), int(h * 0.45)),
            (int(w * 0.05), int(h * 0.65)),
            (int(w * 0.95), int(h * 0.65)),
        ]
        dimmed = sum(
            1 for x, y in scrim_pts
            if max(px[x, y]) < 175
        )
        center_rgb = px[w // 2, int(h * 0.56)]
        is_white_center = min(center_rgb) > 220
        if dimmed < 3 or not is_white_center:
            return None

        # 2. Locate the wide centered blue button ('Remind me tomorrow') around y=60%..78%
        blue_rows = []
        x_start = int(w * 0.30)
        x_end = int(w * 0.70)
        for y in range(int(h * 0.60), int(h * 0.78), 3):
            hits = 0
            for x in range(x_start, x_end, 6):
                r, g, b = px[x, y]
                if b > 170 and r < 100 and 70 < g < 185:
                    hits += 1
            if hits >= 15:
                blue_rows.append(y)

        if blue_rows:
            btn_bottom = max(blue_rows)
            # 'No, thanks' sits centered directly below the blue pill button.
            no_thanks_y = min(int(h * 0.84), btn_bottom + int(h * 0.045))
            return (w // 2, no_thanks_y)

        # Modal detected by scrim + white card even if button color shifted
        return (w // 2, int(h * 0.78))

    def _dismiss_checkin_popup(self, emu, index, stop_event=None):
        """Dismiss the 'Check in successfully!' popup so scrolling & Daily Set work cleanly."""
        # 1. Try UIAutomator labels first
        root = self._dump_ui(emu, index)
        for label in ("no, thanks", "no thanks", "لا، شكراً", "لا شكرا", "got it", "remind me tomorrow"):
            nodes = self._find_nodes(root, [label])
            if nodes:
                self._log(f"Dismissing Check-in popup via '{label}'...")
                self._tap_bounds(emu, index, nodes[0][1])
                self._sleep(1.5, stop_event)
                return True

        # 2. Visual modal detection (WebView hides inner HTML from UIAutomator)
        img = self._capture_screenshot(emu, index)
        dismiss_pt = self._detect_checkin_modal_dismiss_point(img)
        if dismiss_pt:
            self._log(f"Detected Check-in success popup — tapping 'No, thanks' at {dismiss_pt}...")
            self._tap_xy(emu, index, dismiss_pt[0], dismiss_pt[1])
            self._sleep(1.5, stop_event)
            # Verify popup closed; if still dimmed, press Back as fallback
            img_after = self._capture_screenshot(emu, index)
            if self._detect_checkin_modal_dismiss_point(img_after):
                self._log("Check-in popup still visible — pressing Back to dismiss...")
                self._press_back(emu, index)
                self._sleep(1.2, stop_event)
            return True
        return False

    def _is_bing_foreground(self, emu, index, root=None):
        """Return True if com.microsoft.bing is currently the foreground app."""
        if root is not None and self._find_nodes(root, [""], package_filter=BING_PACKAGE):
            return True
        try:
            res = self.emu_mgr.run_adb(
                emu, index, ["shell", "dumpsys", "window"], timeout=10
            )
            out = res.stdout or ""
            for line in out.splitlines():
                if "mCurrentFocus" in line or "mFocusedApp" in line:
                    if BING_PACKAGE in line:
                        return True
        except Exception:
            pass
        return False

    def _ensure_bing_foreground(self, emu, index, stop_event=None, max_wait=16):
        """Make sure Bing app is open and in the foreground; relaunch if it closed."""
        if self._is_bing_foreground(emu, index):
            return True

        for attempt in range(2):
            if stop_event and stop_event.is_set():
                return False
            if attempt > 0:
                self._log("Bing is not in foreground — relaunching Bing app...")
            self.emu_mgr.run_adb(
                emu,
                index,
                ["shell", "monkey", "-p", BING_PACKAGE, "-c", "android.intent.category.LAUNCHER", "1"],
                timeout=15,
            )
            deadline = time.monotonic() + max_wait
            while time.monotonic() < deadline:
                if self._sleep(1.5, stop_event):
                    return False
                if self._is_bing_foreground(emu, index):
                    # Let Bing Home finish rendering its cards
                    if self._sleep(2.5, stop_event):
                        return False
                    return True
        self._log("[WARNING] Could not keep Bing app open in foreground.")
        return False

    def _detect_feedback_popup_close_point(self, img):
        """
        Detect the Bing feedback survey popup ('Get a moment to share your
        experience with us?' with dimmed backdrop, tall white card, and wide
        centered blue 'It's good!' / 'It's not good!' buttons). Returns the
        top-right 'X' close coordinate (x, y) or None.
        """
        if img is None:
            return None
        w, h = img.size
        px = img.load()

        # 1. Dimmed scrim on outer left/right margins (x=3% & 97%, y=35%..65%)
        scrim_pts = [
            (int(w * 0.03), int(h * 0.35)),
            (int(w * 0.97), int(h * 0.35)),
            (int(w * 0.03), int(h * 0.60)),
            (int(w * 0.97), int(h * 0.60)),
        ]
        dimmed = sum(1 for x, y in scrim_pts if max(px[x, y]) < 150)
        if dimmed < 3:
            return None

        # 2. Bright white modal card in upper-middle area
        white_hits = 0
        samples = 0
        for y in range(int(h * 0.22), int(h * 0.42), 10):
            for x in range(int(w * 0.20), int(w * 0.80), 12):
                samples += 1
                if min(px[x, y]) >= 225:
                    white_hits += 1
        if samples == 0 or (white_hits / samples) < 0.65:
            return None

        # 3. Wide centered blue buttons ('It's good!' / 'It's not good!') in y=66%..86%
        blue_rows = 0
        for y in range(int(h * 0.66), int(h * 0.86), 4):
            hits = 0
            for x in range(int(w * 0.25), int(w * 0.75), 6):
                r, g, b = px[x, y]
                if b > 175 and r < 80 and 60 < g < 165:
                    hits += 1
            if hits >= 15:
                blue_rows += 1
        if blue_rows >= 4:
            # Top-right 'X' button inside the white popup card
            return (int(w * 0.87), int(h * 0.205))
        return None

    def _dismiss_startup_dialogs(self, emu, index, root, stop_event=None):
        """
        Dismiss startup/feedback prompts (including 'Get a moment to share your
        experience with us?' and the 'Feedback' form page) without closing Bing.
        """
        # 1. Check XML for feedback survey popup or Feedback page
        if root is not None:
            feedback_popup = self._find_nodes(
                root,
                [
                    "get a moment to share",
                    "share your experience",
                    "sorry to interrupt",
                    "it's good!",
                    "it's not good!",
                ],
                package_filter=None,
            )
            if feedback_popup:
                self._log("Detected Bing feedback survey popup — closing via 'X'...")
                # Look for an explicit clickable close/X button in the upper-right of the modal
                close_bounds = None
                for node in root.iter("node"):
                    if node.attrib.get("clickable") != "true":
                        continue
                    txt = (node.attrib.get("text") or "").strip().lower()
                    desc = (node.attrib.get("content-desc") or "").strip().lower()
                    rid = (node.attrib.get("resource-id") or "").strip().lower()
                    b = _parse_bounds(node.attrib.get("bounds"))
                    if not b:
                        continue
                    cx, cy = (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
                    if cx >= 300 and 100 <= cy <= 360 and (
                        "close" in desc or "close" in rid or "dismiss" in desc or txt in ("x", "×", "✕")
                    ):
                        close_bounds = b
                        break
                if close_bounds:
                    self._tap_bounds(emu, index, close_bounds)
                else:
                    img = self._capture_screenshot(emu, index)
                    if img is not None:
                        w, h = img.size
                        self._tap_xy(emu, index, int(w * 0.87), int(h * 0.205))
                    else:
                        self._press_back(emu, index)
                if self._sleep(1.5, stop_event):
                    return None
                return self._dump_ui(emu, index)

            # Handle the full-screen 'Feedback' form page ('What don't you like?')
            feedback_page = self._find_nodes(
                root,
                [
                    "thanks for taking the time to send us feedback",
                    "what don't you like",
                    "send us feedback",
                ],
                package_filter=None,
            )
            if feedback_page:
                self._log("Bing opened Feedback page — returning to Bing Home...")
                home_nodes = self._find_nodes(root, ["home", "الرئيسية"])
                if home_nodes:
                    self._tap_bounds(emu, index, home_nodes[0][1])
                else:
                    self._press_back(emu, index)
                if self._sleep(1.8, stop_event):
                    return None
                self._ensure_bing_foreground(emu, index, stop_event, max_wait=10)
                return self._dump_ui(emu, index)

            safe_labels = {"not now", "skip", "maybe later", "dismiss", "لاحقاً", "ليس الآن", "تخطي"}
            for node in root.iter("node"):
                if node.attrib.get("package") != BING_PACKAGE:
                    continue
                if node.attrib.get("clickable") != "true":
                    continue
                txt = (node.attrib.get("text") or "").strip().lower()
                desc = (node.attrib.get("content-desc") or "").strip().lower()
                if txt in safe_labels or desc in safe_labels:
                    bounds = _parse_bounds(node.attrib.get("bounds"))
                    if bounds:
                        self._tap_bounds(emu, index, bounds)
                        if self._sleep(1.5, stop_event):
                            return None
                        return self._dump_ui(emu, index)

        # 2. Visual fallback for the feedback survey popup (in case UIAutomator missed it)
        img = self._capture_screenshot(emu, index)
        close_pt = self._detect_feedback_popup_close_point(img)
        if close_pt:
            self._log(f"Detected Bing feedback popup visually — tapping 'X' at {close_pt}...")
            self._tap_xy(emu, index, close_pt[0], close_pt[1])
            if self._sleep(1.5, stop_event):
                return None
            return self._dump_ui(emu, index)

        return root

    def _launch_bing_home(self, emu, index, stop_event=None):
        """Launch Bing app and navigate to its Home tab without accidentally exiting."""
        self._log("Launching Bing app on mobile emulator...")
        if not self._ensure_bing_foreground(emu, index, stop_event, max_wait=18):
            return False

        root = self._dump_ui(emu, index)
        root = self._dismiss_startup_dialogs(emu, index, root, stop_event)
        if stop_event and stop_event.is_set():
            return False

        # Verify Bing didn't crash/exit after launch
        if not self._is_bing_foreground(emu, index, root=root):
            self._log("Bing exited to home screen — reopening Bing app...")
            if not self._ensure_bing_foreground(emu, index, stop_event, max_wait=16):
                return False
            root = self._dump_ui(emu, index)

        # Ensure we are on Home tab (if Bing resumed onto an old WebView tab)
        if not self._find_nodes(root, ["sa_search_box"]):
            home_nodes = self._find_nodes(root, ["home", "الرئيسية"])
            if home_nodes:
                self._tap_bounds(emu, index, home_nodes[0][1])
                self._sleep(2.5, stop_event)
        return True

    def _find_rewards_card_visual(self, img):
        """
        Visual fallback for Bing Home's white `Rewards` glance card in the left
        column below the search bar (characterized by a bright white rounded
        card containing the orange/blue medal icon). Returns (x, y) or None.
        """
        if img is None:
            return None
        if self._detect_feedback_popup_close_point(img):
            return None
        w, h = img.size
        px = img.load()

        # 0. Guard against full-white modal popups or Feedback pages:
        # On real Bing Home, the wallpaper strip between the search bar and the
        # Rewards card (y=55%..59%) is NOT solid pure white.
        gap_white = 0
        gap_total = 0
        for y in range(int(h * 0.55), int(h * 0.59), 4):
            for x in range(int(w * 0.15), int(w * 0.85), 8):
                gap_total += 1
                if min(px[x, y]) >= 235:
                    gap_white += 1
        if gap_total > 0 and (gap_white / gap_total) >= 0.85:
            return None

        # 1. Confirm the white Rewards card exists in the left half (x: 8%..44%, y: 60%..76%)
        white_hits = 0
        total_samples = 0
        for y in range(int(h * 0.62), int(h * 0.74), 6):
            for x in range(int(w * 0.10), int(w * 0.42), 6):
                total_samples += 1
                r, g, b = px[x, y]
                if r >= 235 and g >= 235 and b >= 235:
                    white_hits += 1
        if total_samples == 0 or (white_hits / total_samples) < 0.55:
            return None

        # 2. Confirm the orange/gold medal disc inside the right side of the Rewards card
        medal_pts = []
        for y in range(int(h * 0.64), int(h * 0.76), 2):
            for x in range(int(w * 0.28), int(w * 0.46), 2):
                r, g, b = px[x, y]
                if r > 200 and 100 <= g <= 185 and b < 95:
                    medal_pts.append((x, y))
        if len(medal_pts) >= 6:
            # Tap safely near the center of the white Rewards card
            avg_y = sum(p[1] for p in medal_pts) // len(medal_pts)
            return (int(w * 0.25), max(int(h * 0.64), min(int(h * 0.72), avg_y)))

        # 3. Secondary check: confirm white search bar sits above the card (y: 45%..53%)
        bar_white = 0
        bar_total = 0
        for y in range(int(h * 0.47), int(h * 0.52), 4):
            for x in range(int(w * 0.20), int(w * 0.80), 8):
                bar_total += 1
                r, g, b = px[x, y]
                if r >= 235 and g >= 235 and b >= 235:
                    bar_white += 1
        if bar_total > 0 and (bar_white / bar_total) >= 0.65:
            return (int(w * 0.25), int(h * 0.68))

        return None

    def _open_rewards_from_home(self, emu, index, stop_event=None):
        """Tap the `Rewards` card on Bing Home screen (UIAutomator + visual fallback)."""
        self._log("Searching for Rewards card on Bing Home...")
        for attempt in range(3):
            if stop_event and stop_event.is_set():
                return False
            if not self._ensure_bing_foreground(emu, index, stop_event, max_wait=14):
                return False

            root = self._dump_ui(emu, index)
            if not self._is_bing_foreground(emu, index, root=root):
                self._log("Bing was not open — reopening Bing before looking for Rewards...")
                continue

            # Dismiss late-appearing feedback survey popups or Feedback form pages
            root = self._dismiss_startup_dialogs(emu, index, root, stop_event)
            if stop_event and stop_event.is_set():
                return False

            if root is not None:
                if self._find_nodes(root, ["earn microsoft rewards just for searching"]):
                    self._log(
                        "[WARNING] Bing mobile app appears signed out on this emulator! "
                        "Open this instance once and sign in to your Microsoft account."
                    )
                    return False

                nodes = self._find_nodes(root, ["glance_card_container"])
                rewards_nodes = [
                    (n, b) for n, b in nodes
                    if "reward" in (n.attrib.get("content-desc") or "").lower()
                ]
                if not rewards_nodes:
                    # Also match child text inside glance_card_container
                    for n, b in nodes:
                        child_text = " ".join(
                            (
                                (c.attrib.get("text") or "")
                                + " "
                                + (c.attrib.get("content-desc") or "")
                            ).lower()
                            for c in n.iter("node")
                        )
                        if any(k in child_text for k in ("reward", "المكافآت", "search and earn")):
                            rewards_nodes.append((n, b))
                            break
                if not rewards_nodes:
                    rewards_nodes = self._find_nodes(
                        root, ["rewards", "المكافآت", "search and earn"], package_filter=None
                    )
                if rewards_nodes:
                    self._log("Tapping Rewards card on Bing Home...")
                    self._tap_bounds(emu, index, rewards_nodes[0][1])
                    return self._wait_for_rewards_page_loaded(emu, index, stop_event)

            # Visual fallback (works even if UIAutomator fails with idle-state error)
            img = self._capture_screenshot(emu, index)
            vis_pt = self._find_rewards_card_visual(img)
            if vis_pt:
                self._log(f"Tapping Rewards card on Bing Home (visual match at {vis_pt})...")
                self._tap_xy(emu, index, vis_pt[0], vis_pt[1])
                return self._wait_for_rewards_page_loaded(emu, index, stop_event)

            # If we are inside a tab rather than Bing Home, tap the Home tab
            if root is not None and not self._find_nodes(root, ["sa_search_box"]):
                home_nodes = self._find_nodes(root, ["home", "الرئيسية"])
                if home_nodes:
                    self._tap_bounds(emu, index, home_nodes[0][1])
            if attempt < 2:
                self._sleep(2.5, stop_event)

        self._log("[WARNING] Rewards card not found on Bing Home.")
        return False

    def _is_rewards_loading_splash(self, img):
        """
        Return True if the Rewards WebView is still showing the blank white
        Microsoft 4-color logo loading splash screen.
        """
        if img is None:
            return False
        w, h = img.size
        px = img.load()
        white = 0
        total = 0
        for y in range(int(h * 0.16), int(h * 0.86), 8):
            for x in range(int(w * 0.06), int(w * 0.94), 8):
                # Skip center box where the 4-color Microsoft loading logo sits
                if int(w * 0.34) <= x <= int(w * 0.66) and int(h * 0.34) <= y <= int(h * 0.58):
                    continue
                total += 1
                r, g, b = px[x, y]
                if r >= 246 and g >= 246 and b >= 246:
                    white += 1
        return total > 0 and (white / total) >= 0.92

    def _wait_for_rewards_page_loaded(self, emu, index, stop_event=None, max_wait=30):
        """Wait until the white Microsoft loading splash disappears and Rewards content renders."""
        if self._sleep(3.0, stop_event):
            return False
        deadline = time.monotonic() + max_wait
        logged_wait = False
        while time.monotonic() < deadline:
            if stop_event and stop_event.is_set():
                return False
            img = self._capture_screenshot(emu, index)
            if img is not None and not self._is_rewards_loading_splash(img):
                # Give cards/coins a brief moment to finish animating in
                return not self._sleep(2.0, stop_event)
            if not logged_wait:
                self._log("Waiting for Rewards page to finish loading...")
                logged_wait = True
            if self._sleep(1.5, stop_event):
                return False
        self._log("[WARNING] Rewards page took too long to finish loading; continuing anyway.")
        return True

    def _perform_home_search(self, emu, index, query, stop_event=None):
        """Tap `sa_search_box` on Bing Home and run a mobile search."""
        root = self._dump_ui(emu, index)
        box_nodes = self._find_nodes(root, ["sa_search_box", "ask anything", "search", "ابحث"])
        if not box_nodes:
            home_nodes = self._find_nodes(root, ["home", "الرئيسية"])
            if home_nodes:
                self._tap_bounds(emu, index, home_nodes[0][1])
                if self._sleep(2.0, stop_event):
                    return False
                root = self._dump_ui(emu, index)
                box_nodes = self._find_nodes(root, ["sa_search_box", "ask anything", "search", "ابحث"])

        if box_nodes:
            self._log(f"Running mobile Bing app search: '{query}'")
            self._tap_bounds(emu, index, box_nodes[0][1])
            if self._sleep(1.5, stop_event):
                return False
            self._type_and_enter(emu, index, query)
            if self._sleep(random.uniform(4, 6), stop_event):
                return False
            self._swipe_down(emu, index)
            if self._sleep(random.uniform(2, 3), stop_event):
                return False
            return True
        return False

    # ------------------------------------------------------------------
    # Public execution
    # ------------------------------------------------------------------

    def run(
        self,
        emu,
        instance_index,
        do_checkin=True,
        do_daily_set=True,
        search_queries=None,
        headless=False,
        stop_event=None,
        quit_after=True,
    ):
        """
        Boot the instance, run mobile Bing search -> Rewards -> Streaks Check-in
        -> Today's points Daily Set using UIAutomator + Pillow visual detection.
        """
        if not do_checkin and not do_daily_set and not search_queries:
            return {"ok": True, "checkin": False, "daily_cards": 0, "searched": False}

        self.emu_mgr.launch_instance(
            emu, instance_index, headless=headless, wait_boot=True
        )

        checkin_done = False
        daily_cards = 0
        searched = False
        prev_night_mode = None

        try:
            prev_night_mode = self._force_light_mode(emu, instance_index)

            if not self._launch_bing_home(emu, instance_index, stop_event):
                return {"ok": False, "checkin": False, "daily_cards": 0, "searched": False}

            if search_queries and not (stop_event and stop_event.is_set()):
                if self._perform_home_search(emu, instance_index, search_queries[0], stop_event):
                    searched = True
                    # Return to Bing Home tab (only when we actually navigated into a search)
                    root = self._dump_ui(emu, instance_index)
                    home_nodes = self._find_nodes(root, ["home", "الرئيسية"])
                    if home_nodes:
                        self._tap_bounds(emu, instance_index, home_nodes[0][1])
                    elif self._is_bing_foreground(emu, instance_index, root=root) and not self._find_nodes(root, ["sa_search_box"]):
                        self._press_back(emu, instance_index)
                    self._sleep(2.5, stop_event)
                    # If Back accidentally exited Bing, bring it right back up
                    self._ensure_bing_foreground(emu, instance_index, stop_event, max_wait=12)

            if not self._open_rewards_from_home(emu, instance_index, stop_event):
                return {"ok": False, "checkin": False, "daily_cards": 0, "searched": searched}

            # Check for Streaks -> Check in BEFORE scrolling (it is often already
            # visible right when the Rewards page opens), then scroll gently if needed.
            coin = None
            if do_checkin:
                for step in range(4):
                    if stop_event and stop_event.is_set():
                        break
                    if step > 0:
                        self._swipe_down(emu, instance_index, distance=260)
                        if self._sleep(1.6, stop_event):
                            break
                    root = self._dump_ui(emu, instance_index)
                    coin = self._find_checkin_coin_uiautomator(root)
                    if not coin:
                        img = self._capture_screenshot(emu, instance_index)
                        coin = self._find_gold_checkin_coin(img)
                    if coin:
                        break

            # 1. Check in: tap ringed gold coin (UIAutomator first, Pillow fallback)
            if do_checkin and not (stop_event and stop_event.is_set()):
                if not coin:
                    root = self._dump_ui(emu, instance_index)
                    coin = self._find_checkin_coin_uiautomator(root)
                if not coin:
                    img = self._capture_screenshot(emu, instance_index)
                    coin = self._find_gold_checkin_coin(img)
                if coin:
                    self._log(f"Tapping Bing mobile Check-in coin at {coin}...")
                    self._tap_xy(emu, instance_index, coin[0], coin[1])
                    checkin_done = True
                    self._sleep(random.uniform(2.5, 3.5), stop_event)
                    if not (stop_event and stop_event.is_set()):
                        dismissed = self._dismiss_checkin_popup(emu, instance_index, stop_event)
                        # Post-tap verification: if no success modal appeared, verify
                        # the active coin is no longer unclaimed and retry once if needed.
                        if not dismissed:
                            verify_img = self._capture_screenshot(emu, instance_index)
                            still_coin = self._find_gold_checkin_coin(verify_img)
                            if still_coin:
                                self._log(
                                    f"Check-in coin still active at {still_coin}; retrying tap..."
                                )
                                self._tap_xy(emu, instance_index, still_coin[0], still_coin[1])
                                self._sleep(random.uniform(2.5, 3.5), stop_event)
                                if not (stop_event and stop_event.is_set()):
                                    self._dismiss_checkin_popup(emu, instance_index, stop_event)
                else:
                    self._log("Check-in coin not visible (may already be claimed today).")

            # 2. Scroll down to `Today's points` -> `Daily set` & tap `+10`/`+5` buttons
            if do_daily_set and not (stop_event and stop_event.is_set()):
                self._log("Searching for mobile 'Daily set' cards...")
                self._swipe_down(emu, instance_index, distance=460)
                self._sleep(2.0, stop_event)
                root = self._dump_ui(emu, instance_index)
                buttons = self._find_daily_set_buttons_uiautomator(root)
                if not buttons:
                    img = self._capture_screenshot(emu, instance_index)
                    buttons = self._find_blue_action_buttons(img)
                self._log(f"Detected {len(buttons)} mobile Daily Set button(s).")
                for idx, (bx, by) in enumerate(buttons[:4]):
                    if stop_event and stop_event.is_set():
                        break
                    self._log(f"Opening mobile Daily Set card #{idx + 1} at ({bx}, {by})...")
                    self._tap_xy(emu, instance_index, bx, by)
                    self._sleep(random.uniform(4.5, 6.5), stop_event)
                    self._press_back(emu, instance_index)
                    self._sleep(random.uniform(2.0, 3.5), stop_event)
                    daily_cards += 1

                # 3. Scroll down to `More activities` and complete any remaining `+ 5` cards
                self._log("Searching for 'More activities' cards...")
                for _pass in range(4):
                    if stop_event and stop_event.is_set():
                        break
                    self._swipe_down(emu, instance_index, distance=420)
                    self._sleep(2.0, stop_event)
                    img = self._capture_screenshot(emu, instance_index)
                    more_btns = self._find_peach_more_activity_buttons(img)
                    if not more_btns:
                        # Fallback: look for known Arabic/English More activities titles in UI dump
                        root = self._dump_ui(emu, instance_index)
                        title_nodes = self._find_nodes(
                            root, ["القفل والمفتاح", "بطل ويب جديد", "lock and key", "web hero"]
                        )
                        for _, bounds in title_nodes[:4]:
                            cx = (bounds[0] + bounds[2]) // 2
                            cy = (bounds[1] + bounds[3]) // 2
                            more_btns.append((cx, cy))
                    if not more_btns:
                        continue
                    self._log(f"Detected {len(more_btns)} mobile 'More activities' button(s).")
                    for idx, (bx, by) in enumerate(more_btns[:6]):
                        if stop_event and stop_event.is_set():
                            break
                        self._log(f"Opening 'More activities' card #{idx + 1} at ({bx}, {by})...")
                        self._tap_xy(emu, instance_index, bx, by)
                        self._sleep(random.uniform(4.5, 6.5), stop_event)
                        self._press_back(emu, instance_index)
                        self._sleep(random.uniform(2.0, 3.5), stop_event)
                        daily_cards += 1

            if checkin_done:
                self.mark_mobile_checkin_done()

            self._log(
                f"Mobile app run complete (search={'yes' if searched else 'no'}, "
                f"check-in={'yes' if checkin_done else 'no'}, activities={daily_cards})."
            )
            return {
                "ok": True,
                "checkin": checkin_done,
                "daily_cards": daily_cards,
                "searched": searched,
            }
        finally:
            self._restore_night_mode(emu, instance_index, prev_night_mode)
            if quit_after:
                self.emu_mgr.quit_instance(emu, instance_index)
