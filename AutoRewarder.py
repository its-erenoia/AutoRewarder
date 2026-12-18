"""
Main entry point for the AutoRewarder application.

By default this script launches the desktop GUI (pywebview). When invoked
with the `--headless` flag — typically by the OS-level autostart entry
that the "Start with Windows/Linux" toggle installs — it delegates to
`AutoRewarder_CLI.main()`, which drives scheduled runs for every enabled
account without bringing up a window.

Usage:
    # GUI:
    python AutoRewarder.py

    # Headless / scheduled:
    python AutoRewarder.py --headless [--account <id-or-label>]
"""

import argparse
import os
import sys

if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "--headless", action="store_true", help="Run in headless/background mode"
    )
    args, _ = parser.parse_known_args()

    # Delegate to the CLI runner when --headless is set. Any remaining args
    # (e.g., --account, --pc, --mobile) stay in sys.argv so the CLI parser
    # can consume them.
    if args.headless:
        if "--headless" in sys.argv:
            sys.argv.remove("--headless")

        from AutoRewarder_CLI import main as headless_main

        headless_main()
        sys.exit(0)

    # GUI path — import webview + the API lazily so the headless path doesn't
    # pay for the pywebview import cost.
    import webview

    from src.api import AutoRewarderAPI
    from src.config import GUI_DIR, ASSETS_DIR

    api = AutoRewarderAPI()
    window = webview.create_window(
        title="AutoRewarder",
        url=os.path.join(GUI_DIR, "index.html"),
        js_api=api,
        width=680,
        height=840,
        resizable=False,
        minimized=False,
        hidden=False,
        background_color="#0b0d12",
    )
    api.set_window(window)  # pass window reference to AutoRewarderAPI for logging

    def _bring_to_front(*_args):
        """Ensure the window restores and comes to the foreground on launch."""
        if window is None:
            return
        try:
            window.restore()
            window.show()
        except Exception:
            pass
        if sys.platform == "win32":
            try:
                import ctypes

                user32 = ctypes.windll.user32
                hwnd = user32.FindWindowW(None, "AutoRewarder")
                if hwnd:
                    SW_RESTORE = 9
                    user32.ShowWindow(hwnd, SW_RESTORE)
                    user32.SetForegroundWindow(hwnd)
            except Exception:
                pass
        try:
            # Brief on_top pulse forces Windows to raise the window above others.
            window.on_top = True
            import threading

            def _clear_top():
                try:
                    window.on_top = False
                except Exception:
                    pass

            t = threading.Timer(0.35, _clear_top)
            t.daemon = True
            t.start()
        except Exception:
            pass

    if window is not None:
        window.events.shown += _bring_to_front

    # Secondary windows (History, Statistics) are independent pywebview windows.
    # pywebview keeps the process alive as long as ANY window is open, so once
    # the main window is genuinely closed — the X with close-to-tray off, or
    # "Exit" from the tray — we must tear the others down too, otherwise they
    # stay on screen and the app never actually quits. The `closed` event only
    # fires on a real close (the tray "hide" path returns from `closing`
    # without closing), so this is the right hook.
    def _destroy_secondary_windows(*_args):
        for other in list(webview.windows):
            if other is not window:
                try:
                    other.destroy()
                except Exception as e:
                    # Don't re-raise: that would abort teardown and leave the
                    # remaining windows open. Log to stdout (the main window is
                    # being destroyed, so evaluate_js logging isn't reliable
                    # here) and keep closing the rest.
                    print(f"[WARNING] Could not close secondary window: {e}")

    if window is not None:
        window.events.closed += _destroy_secondary_windows

    # User-controlled: when False, the X button quits the app normally and
    # we don't install the tray at all. Read once at startup — flipping the
    # toggle in Settings takes effect on next launch (consistent with how
    # hide_browser and autostart are persisted).
    close_to_tray = api.get_close_to_tray()

    allow_exit = {"value": False}
    tray_ref = {"icon": None}

    def _force_shutdown():
        """Cleanly tear down active runs, tray, and all webview windows, with a
        guaranteed exit fallback so Exit works even when minimized or hidden."""
        import threading
        import time

        allow_exit["value"] = True

        # Stop any active run / browser in the background so it cannot block exit.
        def _stop_api():
            try:
                api.stop()
            except Exception:
                pass

        threading.Thread(target=_stop_api, daemon=True).start()

        # Hide & stop the tray icon first so it disappears immediately.
        icon_obj = tray_ref.get("icon")
        if icon_obj is not None:
            try:
                icon_obj.visible = False
            except Exception:
                pass
            try:
                icon_obj.stop()
            except Exception:
                pass

        # Destroy all pywebview windows from a daemon thread (off pystray's
        # Win32 callback thread). On Windows WinForms, hidden or minimized
        # windows can ignore or stall destroy(), so we also fall back to
        # os._exit(0) after a short grace period if webview.start() hasn't
        # returned.
        def _teardown_and_exit():
            for w in list(webview.windows):
                try:
                    w.destroy()
                except Exception:
                    pass
            # Give webview.start() a brief moment to return cleanly.
            time.sleep(1.0)
            os._exit(0)

        threading.Thread(target=_teardown_and_exit, daemon=True).start()

    def _install_tray(app_window):
        try:
            import pystray  # type: ignore
            from PIL import Image
        except Exception as e:
            print(f"[WARNING] Tray disabled: {e}")
            return None

        def on_closing():
            if allow_exit["value"]:
                return True
            try:
                app_window.hide()
            except Exception:
                pass
            return False

        def on_show(icon, item):
            _bring_to_front()

        def on_exit(icon, item):
            _force_shutdown()

        try:
            with Image.open(os.path.join(ASSETS_DIR, "icon.ico")) as img:
                image = img.copy()
        except Exception:
            image = Image.new("RGB", (64, 64), (0, 0, 0))

        menu = pystray.Menu(
            pystray.MenuItem("Open", on_show, default=True),
            pystray.MenuItem("Exit", on_exit),
        )
        icon = pystray.Icon("AutoRewarder", image, "AutoRewarder", menu)
        tray_ref["icon"] = icon
        app_window.events.closing += on_closing
        icon.run_detached()
        return icon

    # Install the tray for its side effects (closing handler + detached icon
    # thread). The returned icon keeps itself alive via run_detached().
    if close_to_tray:
        _install_tray(window)

    if sys.platform == "win32":
        icon_file = "icon.ico"
        webview.start(icon=os.path.join(ASSETS_DIR, icon_file))
    else:
        icon_file = "icon.png"
        webview.start(icon=os.path.join(ASSETS_DIR, icon_file), gui="qt")

    # Ensure tray and process terminate cleanly once the GUI loop ends.
    if tray_ref["icon"] is not None:
        try:
            tray_ref["icon"].visible = False
            tray_ref["icon"].stop()
        except Exception:
            pass
    try:
        api.stop()
    except Exception:
        pass
    os._exit(0)
