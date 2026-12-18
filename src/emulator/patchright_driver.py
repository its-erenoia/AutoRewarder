"""Patchright (Playwright) persistent-profile browser driver for MS Edge.

Provides `PatchrightDriverManager` as a drop-in parallel alternative to the
Selenium-based `DriverManager`. Uses the locally installed Microsoft Edge
browser (`channel="msedge"`) with each account's existing `EdgeProfile/`,
native per-account proxy support (including authenticated HTTP/SOCKS5),
native mobile device/touch emulation, and direct CDP session access.
"""

import os
import shutil
import subprocess
import threading
from urllib.parse import urlparse


def parse_proxy_url(proxy_url):
    """
    Parse a proxy URL (e.g. `http://user:pass@host:8080` or
    `socks5://host:1080`) into a Playwright/Patchright proxy dict.

    Returns:
        dict | None: `{"server": ..., "username": ..., "password": ...}`
        or None if blank/invalid.
    """
    raw = str(proxy_url or "").strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = "http://" + raw
    parsed = urlparse(raw)
    if not parsed.hostname:
        return None
    port_part = f":{parsed.port}" if parsed.port else ""
    server = f"{parsed.scheme}://{parsed.hostname}{port_part}"
    cfg = {"server": server}
    if parsed.username is not None:
        cfg["username"] = parsed.username
    if parsed.password is not None:
        cfg["password"] = parsed.password
    return cfg


class _SwitchToAdapter:
    """Minimal Selenium-like `driver.switch_to` adapter backed by Patchright."""

    def __init__(self, session):
        self._session = session

    def window(self, handle):
        pages = self._session.context.pages
        for idx, page in enumerate(pages):
            if f"page-{idx}" == handle or str(id(page)) == handle:
                self._session._page = page
                try:
                    page.bring_to_front()
                except Exception:
                    pass
                return
        if pages:
            self._session._page = pages[0]


def _selector_for_by(by, value):
    """Translate Selenium `(By.*, value)` arguments into a Playwright selector."""
    b = str(by or "css selector").strip().lower()
    val = str(value or "")
    if b in ("css selector", "css"):
        return val
    if b == "xpath":
        return f"xpath={val}"
    if b == "id":
        return f"#{val}"
    if b == "name":
        return f'[name="{val}"]'
    if b == "class name":
        return f".{val}"
    if b == "tag name":
        return val
    if b == "link text":
        return f'a:text-is("{val}")'
    if b == "partial link text":
        return f'a:has-text("{val}")'
    return val


class PatchrightElement:
    """Selenium WebElement-compatible wrapper around a Patchright Locator."""

    def __init__(self, locator, page):
        self._locator = locator
        self._page = page

    @property
    def locator(self):
        return self._locator

    def click(self):
        self._locator.click()

    def clear(self):
        try:
            self._locator.click(timeout=5000)
            self._page.keyboard.press("Control+A")
            self._page.keyboard.press("Backspace")
        except Exception:
            self._locator.fill("")

    def send_keys(self, *values):
        for val in values:
            s = str(val)
            # Map Selenium Keys.RETURN / Keys.ENTER (\ue006 / \ue007)
            if s in ("\ue006", "\ue007", "\n", "\r"):
                self._page.keyboard.press("Enter")
            else:
                try:
                    self._page.keyboard.type(s, delay=0)
                except Exception:
                    self._locator.press_sequentially(s, delay=0)

    @property
    def text(self):
        try:
            return self._locator.inner_text() or ""
        except Exception:
            try:
                return self._locator.text_content() or ""
            except Exception:
                return ""

    def get_attribute(self, name):
        try:
            return self._locator.get_attribute(name)
        except Exception:
            return None

    def is_displayed(self):
        try:
            return bool(self._locator.is_visible())
        except Exception:
            return False

    def is_enabled(self):
        try:
            return bool(self._locator.is_enabled())
        except Exception:
            return False

    def is_selected(self):
        try:
            return bool(self._locator.is_checked())
        except Exception:
            return False

    @property
    def rect(self):
        box = self._locator.bounding_box() or {
            "x": 0,
            "y": 0,
            "width": 0,
            "height": 0,
        }
        return dict(box)

    @property
    def tag_name(self):
        try:
            return str(self._locator.evaluate("el => el.tagName.toLowerCase()") or "")
        except Exception:
            return ""

    @property
    def location(self):
        box = self._locator.bounding_box() or {"x": 0, "y": 0}
        return {"x": box["x"], "y": box["y"]}

    @property
    def size(self):
        box = self._locator.bounding_box() or {"width": 0, "height": 0}
        return {"width": box["width"], "height": box["height"]}

    def find_element(self, by, value):
        from selenium.common.exceptions import NoSuchElementException

        sel = _selector_for_by(by, value)
        loc = self._locator.locator(sel)
        if loc.count() == 0:
            raise NoSuchElementException(f"No element matching {by}={value}")
        return PatchrightElement(loc.first, self._page)

    def find_elements(self, by, value):
        sel = _selector_for_by(by, value)
        loc = self._locator.locator(sel)
        cnt = loc.count()
        return [PatchrightElement(loc.nth(i), self._page) for i in range(cnt)]


class PatchrightSession:
    """
    Active Patchright browser session with both native Playwright access
    (`.context`, `.page`, `.new_cdp_session()`) and a lightweight compatibility
    layer for shared helpers (`detect_captcha`, `scrape_points_balance`, etc.).
    """

    engine = "patchright"

    def __init__(self, playwright, context, page, logger=None):
        self._pw = playwright
        self.context = context
        self._page = page
        self._logger = logger
        self._cdp = None
        self._closed = False
        self._owner_thread = threading.get_ident()
        self.switch_to = _SwitchToAdapter(self)

    @property
    def page(self):
        pages = self.context.pages
        if self._page is None or self._page.is_closed():
            if pages:
                self._page = pages[-1]
            else:
                self._page = self.context.new_page()
        return self._page

    @property
    def current_url(self):
        try:
            return self.page.url or ""
        except Exception:
            return ""

    @property
    def title(self):
        try:
            return self.page.title() or ""
        except Exception:
            return ""

    @property
    def page_source(self):
        try:
            return self.page.content() or ""
        except Exception:
            return ""

    @property
    def window_handles(self):
        return [str(id(p)) for p in self.context.pages if not p.is_closed()]

    @property
    def current_window_handle(self):
        return str(id(self.page))

    def get(self, url, timeout=30000):
        """Navigate the active page to `url`."""
        return self.page.goto(url, wait_until="domcontentloaded", timeout=timeout)

    def back(self):
        self.page.go_back(wait_until="domcontentloaded")

    def refresh(self):
        self.page.reload(wait_until="domcontentloaded")

    def close(self):
        try:
            self.page.close()
        except Exception:
            pass

    def get_cookies(self):
        try:
            return self.context.cookies()
        except Exception:
            return []

    def set_page_load_timeout(self, seconds):
        try:
            self.page.set_default_navigation_timeout(int(float(seconds) * 1000))
        except Exception:
            pass

    def find_element(self, by, value):
        from selenium.common.exceptions import NoSuchElementException

        sel = _selector_for_by(by, value)
        loc = self.page.locator(sel)
        if loc.count() == 0:
            raise NoSuchElementException(f"No element matching {by}={value}")
        return PatchrightElement(loc.first, self.page)

    def find_elements(self, by, value):
        sel = _selector_for_by(by, value)
        loc = self.page.locator(sel)
        cnt = loc.count()
        return [PatchrightElement(loc.nth(i), self.page) for i in range(cnt)]

    def set_script_timeout(self, seconds):
        """Record async script timeout in milliseconds for execute_async_script."""
        try:
            self._script_timeout_ms = max(1000, int(float(seconds) * 1000))
        except Exception:
            self._script_timeout_ms = 15000

    def execute_script(self, script, *args):
        """
        Execute JavaScript in the active page.

        Supports both Selenium-style `return ...` / `arguments[0]` scripts and
        plain IIFE expressions used by `detect_captcha` and `scrape_points_balance`.
        """
        src = str(script or "").strip()
        if args:
            # Unwrap PatchrightElement arguments into live ElementHandles when possible.
            unwrapped = []
            for a in args:
                if isinstance(a, PatchrightElement):
                    unwrapped.append(a.locator.element_handle())
                else:
                    unwrapped.append(a)
            # Use a regular function with .apply() so `arguments` works in strict mode.
            wrapped = f"(args) => (function() {{ {src} }}).apply(null, args)"
            return self.page.evaluate(wrapped, unwrapped)
        if "return " in src and not src.startswith("("):
            wrapped = f"() => {{ {src} }}"
            return self.page.evaluate(wrapped)
        return self.page.evaluate(src)

    def execute_async_script(self, script, *args):
        """
        Execute a Selenium-style async JS snippet whose last `arguments` entry
        is the completion callback (`var cb = arguments[arguments.length - 1]`).
        """
        src = str(script or "").strip()
        timeout_ms = getattr(self, "_script_timeout_ms", 15000)
        unwrapped = []
        for a in args:
            if isinstance(a, PatchrightElement):
                unwrapped.append(a.locator.element_handle())
            else:
                unwrapped.append(a)
        wrapped = (
            "(payload) => new Promise((resolve, reject) => {"
            " const timer = setTimeout(() => reject(new Error('Async script timeout')), payload.timeout);"
            " const cb = (val) => { clearTimeout(timer); resolve(val); };"
            " try {"
            "  (function() { " + src + " }).apply(null, [...payload.args, cb]);"
            " } catch (err) { clearTimeout(timer); reject(err); }"
            "})"
        )
        return self.page.evaluate(wrapped, {"args": unwrapped, "timeout": timeout_ms})

    def new_cdp_session(self):
        """Return (and cache) a CDP session bound to the active page."""
        if self._cdp is None:
            self._cdp = self.context.new_cdp_session(self.page)
        return self._cdp

    def execute_cdp_cmd(self, cmd, params=None):
        """Send a raw Chrome DevTools Protocol command to the active page."""
        cdp = self.new_cdp_session()
        return cdp.send(cmd, params or {})

    def set_user_agent_override(self, user_agent, platform=None, metadata=None):
        """Temporarily override the browser User-Agent via CDP (e.g. Weekly Quest)."""
        payload = {"userAgent": str(user_agent)}
        if platform:
            payload["platform"] = str(platform)
        if metadata:
            payload["userAgentMetadata"] = dict(metadata)
        return self.execute_cdp_cmd("Emulation.setUserAgentOverride", payload)

    def quit(self):
        """Cleanly close the browser context and stop Patchright."""
        if self._closed:
            return
        self._closed = True
        try:
            if self._cdp is not None:
                try:
                    self._cdp.detach()
                except Exception:
                    pass
                self._cdp = None
            if self.context is not None:
                try:
                    self.context.close()
                except Exception:
                    pass
        finally:
            if self._pw is not None:
                try:
                    self._pw.stop()
                except Exception:
                    pass


class PatchrightDriverManager:
    """
    Manages a persistent MS Edge context via Patchright for a single account.

    Mirrors `DriverManager`'s public API so AutoRewarder can switch between
    `selenium` and `patchright` cleanly via a feature flag.
    """

    _CACHE_REL_PATHS = (
        os.path.join("Default", "Cache"),
        os.path.join("Default", "Code Cache"),
        os.path.join("Default", "GPUCache"),
        os.path.join("Default", "Service Worker", "CacheStorage"),
        os.path.join("Default", "Service Worker", "ScriptCache"),
        "GrShaderCache",
        "ShaderCache",
        "GraphiteDawnCache",
        "ProvenanceData",
        "component_crx_cache",
        "Crashpad",
        "OptGuideOnDeviceModel",
    )

    MOBILE_USER_AGENT = (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_2_1 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 "
        "Mobile/15E148 Safari/604.1"
    )
    MOBILE_VIEWPORT = {"width": 412, "height": 915}
    DESKTOP_VIEWPORT = {"width": 1920, "height": 1080}

    def __init__(self, profile_path=None, hide_browser=False, logger=None, proxy=None):
        self.profile_path = profile_path
        self.hide_browser = bool(hide_browser)
        self._logger = logger
        self.proxy = proxy

    def _log(self, message):
        if self._logger:
            self._logger(message)

    def _cleanup_stale_edge_processes(self):
        """Gracefully close stale msedge.exe processes holding this profile_path."""
        if os.name != "nt" or not self.profile_path:
            return
        try:
            norm_prof = os.path.normpath(self.profile_path).replace("'", "''")
            ps_cmd = (
                f"$pids = Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
                f"Where-Object {{ $_.CommandLine -like '*{norm_prof}*' }} | "
                f"Select-Object -ExpandProperty ProcessId; "
                f"if ($pids) {{ "
                f"  foreach ($pidItem in $pids) {{ "
                f"    $p = Get-Process -Id $pidItem -ErrorAction SilentlyContinue; "
                f"    if ($p -and $p.MainWindowHandle -ne 0) {{ $null = $p.CloseMainWindow() }} "
                f"  }}; "
                f"  Start-Sleep -Milliseconds 1500; "
                f"  foreach ($pidItem in $pids) {{ "
                f"    Stop-Process -Id $pidItem -Force -ErrorAction SilentlyContinue "
                f"  }} "
                f"}}"
            )
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                timeout=10,
                creationflags=0x08000000,
            )
        except Exception as e:
            self._log(f"[WARNING] Could not clean up stale Edge processes: {e}")

    def setup_driver(self, headless=None, disable_identity=False, mobile=False):
        """
        Launch a persistent MS Edge context via Patchright for this profile.

        Returns:
            PatchrightSession: Active browser session wrapper.
        """
        if not self.profile_path:
            raise RuntimeError(
                "No account selected: cannot start the browser. "
                "Create or select an account first."
            )

        try:
            from patchright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError(
                "Patchright is not installed. Run `pip install patchright` first."
            ) from exc

        if headless is None:
            headless = self.hide_browser

        self._cleanup_stale_edge_processes()

        for stale in (
            "DevToolsActivePort",
            "SingletonLock",
            "SingletonCookie",
            "SingletonSocket",
        ):
            p = os.path.join(self.profile_path, stale)
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass

        os.makedirs(self.profile_path, exist_ok=True)

        args = [
            "--profile-directory=Default",
            "--disable-dev-shm-usage",
            "--no-default-browser-check",
            "--no-first-run",
        ]
        if disable_identity:
            args.append(
                "--disable-features=msImplicitSignin,AadSsoUrlInterceptionEnabled,"
                "WebOtpBackendAuto,IdentityConsistency,msIdentityWebSignIn,"
                "msEdgeIdentitySyncInterception"
            )
            args.append("--disable-sync")

        launch_kwargs = {
            "user_data_dir": self.profile_path,
            "channel": "msedge",
            "headless": bool(headless),
            "args": args,
        }

        if mobile:
            launch_kwargs["no_viewport"] = False
            launch_kwargs["user_agent"] = self.MOBILE_USER_AGENT
            launch_kwargs["viewport"] = dict(self.MOBILE_VIEWPORT)
            launch_kwargs["device_scale_factor"] = 3
            launch_kwargs["is_mobile"] = True
            launch_kwargs["has_touch"] = True
        else:
            # Patchright stealth best practice: native OS viewport (no CDP device-metrics override).
            launch_kwargs["no_viewport"] = True
            if headless:
                args.append("--window-size=1920,1080")

        proxy_cfg = parse_proxy_url(self.proxy)
        if proxy_cfg:
            launch_kwargs["proxy"] = proxy_cfg

        pw = sync_playwright().start()
        try:
            context = pw.chromium.launch_persistent_context(**launch_kwargs)
            page = context.pages[0] if context.pages else context.new_page()
            return PatchrightSession(pw, context, page, logger=self._logger)
        except Exception:
            try:
                pw.stop()
            except Exception:
                pass
            raise

    def cleanup_profile_cache(self):
        """Prune bloated Edge cache folders without touching login sessions."""
        if not self.profile_path or not os.path.isdir(self.profile_path):
            return 0

        freed_bytes = 0
        for rel_path in self._CACHE_REL_PATHS:
            target = os.path.join(self.profile_path, rel_path)
            if not os.path.isdir(target):
                continue
            try:
                dir_size = 0
                for root, _dirs, files in os.walk(target):
                    for fname in files:
                        fpath = os.path.join(root, fname)
                        try:
                            dir_size += os.path.getsize(fpath)
                        except OSError:
                            pass
                shutil.rmtree(target, ignore_errors=True)
                if not os.path.exists(target):
                    freed_bytes += dir_size
            except OSError:
                pass

        if freed_bytes >= 512 * 1024:
            freed_mb = freed_bytes / (1024 * 1024)
            self._log(f"Cleaned Edge profile cache ({freed_mb:.1f} MB freed).")
        return freed_bytes

    def close_running_edge(self):
        """No-op kept for parity with `DriverManager`."""
        return
