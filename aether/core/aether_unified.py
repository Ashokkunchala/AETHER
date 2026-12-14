"""
Unified AETHER - realtime voice + system control + Android bridge.
"""

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from aether.android_bridge.adb_controller import AndroidController
from aether.config.settings import config
from aether.control.laptop import LaptopController
from aether.control.system_controller import SystemController
from aether.core.agent.aether_agent import AETHERAgent

logger = logging.getLogger("aether.unified")


class AETHERUnified:
    def __init__(self, on_event: Callable[[str, dict[str, Any]], None] | None = None):
        self.system = SystemController()
        self.laptop = LaptopController()
        self.android = AndroidController()
        self.agent = AETHERAgent(machine=self.laptop, on_event=on_event)
        self.memory = None  # created lazily; chromadb is optional and heavy
        self.running = False

        logger.info("AETHER Unified initialized")
        logger.info("System Control: ONLINE")
        logger.info("Android Devices: %d", len(self.android.devices))

    async def initialize(self):
        await self.agent.initialize()
        logger.info("All systems online")

    @property
    def memory_store(self):
        if self.memory is None and config.memory_enabled:
            from aether.memory.vector_store import VectorMemory

            self.memory = VectorMemory()
        return self.memory

    async def process_command(self, command: str) -> dict[str, Any]:
        """Process natural language command (typed fallback, no server needed)."""
        logger.info("Processing: %s", command)
        cmd_lower = command.lower()

        # System commands
        if "open" in cmd_lower:
            for app in ["chrome", "edge", "firefox", "notepad", "calculator", "vscode", "cmd"]:
                if app in cmd_lower:
                    result = self.laptop.open_app(app)
                    return {"response": f"Opening {app}", "result": result}

        # Chrome browser bridge (AETHER browser autonomy). Routed after the
        # app launcher so "open chrome" still launches the Chrome app; browser
        # commands go through the engine/backend with its approval gates.
        # System-exclusive verbs (shutdown/volume/...) are never browser-routed.
        _system_exclusive = any(
            word in cmd_lower
            for word in ("shutdown", "restart", "lock", "volume", "mute", "android")
        )
        if not _system_exclusive and (
            cmd_lower.startswith(("http://", "https://"))
            or any(
                hint in cmd_lower
                for hint in (
                    "browser", "chrome", "tab", "website", "webpage", "web page",
                    "browse", "google", "search", "this page", "current page",
                )
            )
        ):
            handled = await self._process_browser_command(cmd_lower, command)
            if handled is not None:
                return handled

        if "volume" in cmd_lower:
            if "up" in cmd_lower or "increase" in cmd_lower:
                vol = self.laptop.get_volume()
                if vol.get("success"):
                    new_vol = min(100, int(vol.get("volume", 0)) + 10)
                    self.laptop.set_volume(new_vol)
                    return {"response": f"Volume increased to {new_vol}%"}
            elif "down" in cmd_lower or "decrease" in cmd_lower:
                vol = self.laptop.get_volume()
                if vol.get("success"):
                    new_vol = max(0, int(vol.get("volume", 0)) - 10)
                    self.laptop.set_volume(new_vol)
                    return {"response": f"Volume decreased to {new_vol}%"}
            elif "mute" in cmd_lower:
                self.laptop.set_mute(True)
                return {"response": "Muted"}
            elif "unmute" in cmd_lower:
                self.laptop.set_mute(False)
                return {"response": "Unmuted"}

        if "screenshot" in cmd_lower:
            return {"response": "Screenshot needs explicit scope, destination and fresh confirmation in the desktop registry. No capture performed.",
                    "result": {"success": False, "captured": False}}

        if "shutdown" in cmd_lower:
            self.laptop.shutdown(10)
            return {"response": "Shutting down in 10 seconds"}

        if "restart" in cmd_lower:
            self.laptop.restart(10)
            return {"response": "Restarting in 10 seconds"}

        if "lock" in cmd_lower:
            self.laptop.lock()
            return {"response": "Locking system"}

        # Android commands
        if "android" in cmd_lower and self.android.devices:
            if "screenshot" in cmd_lower:
                result = self.android.screenshot()
                return {"response": "Android screenshot taken", "result": result}
            if "home" in cmd_lower:
                self.android.home()
                return {"response": "Pressed home on Android"}
            if "back" in cmd_lower:
                self.android.back()
                return {"response": "Pressed back on Android"}

        return {"response": "Command processed", "command": command}

    async def _process_browser_command(self, cmd_lower: str, command: str) -> dict[str, Any] | None:
        """Handle Chrome bridge commands from the typed/voice fallback router.

        Returns None when the command is not a browser command (the caller
        continues with the other keyword handlers). Only SAFE/LOW browser
        actions run here; approvals and MEDIUM+ actions stay in the engine's
        gated flows (side panel / chat chrome_command).
        """
        import re
        from urllib.parse import quote_plus

        from aether.chrome_client import (
            fetch_approvals,
            fetch_status,
            set_automation,
            submit_action,
        )
        from aether.chrome_control import ChromeError

        def fail(exc: ChromeError) -> dict[str, Any]:
            return {
                "response": f"Browser command failed: {exc.code}: {exc.message}",
                "result": {"success": False, "code": exc.code, "error": exc.message},
            }

        try:
            # --- emergency stop / resume (works even with Chrome offline) ---
            if any(phrase in cmd_lower for phrase in (
                "stop browser", "browser stop", "pause browser", "browser pause",
                "stop chrome", "chrome stop", "stop automation", "pause automation",
                "stop browsing",
            )):
                status = await set_automation(True)
                return {"response": "Browser automation paused", "result": status}
            if any(phrase in cmd_lower for phrase in (
                "resume browser", "browser resume", "resume automation",
                "unpause browser", "unpause automation", "start browser",
            )):
                status = await set_automation(False)
                return {"response": "Browser automation resumed", "result": status}

            # --- status / pending approvals ---
            if "status" in cmd_lower or "approval" in cmd_lower:
                status = await fetch_status()
                approvals = await fetch_approvals()
                return {
                    "response": (
                        "Chrome bridge connected; browser automation "
                        + ("PAUSED" if status.get("stopped") else "running")
                        + (f"; {len(approvals)} action(s) awaiting approval" if approvals else "")
                    ),
                    "result": {
                        "success": True,
                        "bridge_connected": bool(status.get("bridge_connected")),
                        "stopped": bool(status.get("stopped")),
                        "pending_approvals": approvals,
                    },
                }

            # --- screenshot of the active tab ---
            if "screenshot" in cmd_lower:
                response = await submit_action("screenshot", {})
                result = response.get("result") or {}
                return {
                    "response": f"Browser screenshot saved to {result.get('path', 'unknown path')}",
                    "result": {"success": True, **result},
                }

            # --- read / summarise the current page ---
            if any(phrase in cmd_lower for phrase in (
                "read page", "read this page", "read the page", "what's on this page",
                "whats on this page", "what is on this page", "summarize this page",
                "summarise this page", "summarize the page", "summarise the page",
                "explain this page", "explain the page", "current page",
            )):
                response = await submit_action("get_page_info", {})
                page = ((response.get("result") or {}).get("page")) or {}
                excerpt = str(page.get("text_excerpt") or "")[:800]
                return {
                    "response": f"Page: {page.get('title') or 'no title'} - {page.get('url') or ''}",
                    "result": {
                        "success": True,
                        "title": page.get("title"),
                        "url": page.get("url"),
                        "text_excerpt": excerpt,
                    },
                }

            # --- list / count tabs ---
            if any(phrase in cmd_lower for phrase in (
                "list tabs", "which tabs", "how many tabs", "open tabs", "all tabs",
            )):
                response = await submit_action("list_tabs", {})
                tabs = (response.get("result") or {}).get("tabs") or []
                titles = [f"{t.get('id')}: {t.get('title') or t.get('url')}" for t in tabs[:10]]
                return {
                    "response": f"{len(tabs)} tab(s) open: " + ("; ".join(titles) or "none"),
                    "result": {"success": True, "count": len(tabs), "tabs": tabs[:10]},
                }

            # --- open one or many URLs ("open these three urls ...") ---
            urls = re.findall(r"https?://[^\s\"'<>]+", command)
            urls = [u.rstrip(".,;:!?)") for u in urls]
            wants_open = any(w in cmd_lower for w in ("open", "go to", "visit", "navigate", "launch"))
            if urls and wants_open:
                opened = []
                for index, url in enumerate(urls[:5]):
                    response = await submit_action(
                        "create_tab", {"url": url, "active": index == 0},
                    )
                    tab = (response.get("result") or {}).get("tab") or {}
                    opened.append({"url": url, "tab_id": tab.get("id")})
                return {
                    "response": f"Opened {len(opened)} tab(s)",
                    "result": {"success": True, "opened": opened},
                }

            # --- history / refresh ---
            if any(phrase in cmd_lower for phrase in ("go back", "page back", "browser back")):
                response = await submit_action("go_back", {})
                return {"response": "Went back", "result": {"success": True, **response}}
            if any(phrase in cmd_lower for phrase in ("go forward", "page forward", "browser forward")):
                response = await submit_action("go_forward", {})
                return {"response": "Went forward", "result": {"success": True, **response}}
            if any(phrase in cmd_lower for phrase in ("refresh", "reload")):
                response = await submit_action("reload", {})
                return {"response": "Page reloaded", "result": {"success": True, **response}}

            # --- web search ---
            match = re.search(r"\b(?:search(?:\s+for)?|google)\s+(?:for\s+)?(.+)", cmd_lower)
            if match:
                query = match.group(1).strip().strip("\"'")
                if query:
                    url = f"https://www.google.com/search?q={quote_plus(query)}"
                    response = await submit_action("create_tab", {"url": url, "active": True})
                    tab = (response.get("result") or {}).get("tab") or {}
                    return {
                        "response": f"Searched Google for: {query}",
                        "result": {"success": True, "query": query, "url": url, "tab_id": tab.get("id")},
                    }

        except ChromeError as exc:
            return fail(exc)

        # Nothing mapped. Strong browser wording gets honest guidance; weak
        # matches (e.g. a bare "search") fall through to the other handlers.
        strong_browser_words = (
            "browser", "chrome", "tab", "website", "webpage", "web page",
            "this page", "current page",
        )
        if cmd_lower.startswith(("http://", "https://")) or any(
            word in cmd_lower for word in strong_browser_words
        ):
            return {
                "response": (
                    "Browser commands I handle: open <url>, search <query>, read/summarize "
                    "this page, list tabs, go back/forward, refresh, screenshot, "
                    "browser status, stop/resume browser. For click, fill or close "
                    "tab, use the chat (chrome_command) - those ask for approval."
                ),
                "result": {"success": False, "code": "UNMAPPED_BROWSER_COMMAND"},
            }
        return None

    async def start_realtime(self, *, call_mode: bool = False):
        """Start real-time voice mode (blocks until cancelled).

        ``call_mode=True`` skips the wake word and keeps the line open until
        cancelled, like answering a phone call.
        """
        self.running = True
        logger.info("Starting real-time AETHER mode%s...", " (call)" if call_mode else "")
        await self.agent.start(call_mode=call_mode)

    async def stop(self):
        self.running = False
        await self.agent.stop()
        logger.info("AETHER stopped")


async def main():
    logging.basicConfig(level=logging.INFO)
    aether = AETHERUnified()
    await aether.initialize()
    print("\n" + "=" * 60)
    print("AETHER UNIFIED SYSTEM ONLINE")
    print("=" * 60)
    print("System Control: READY")
    print(f"Android Devices: {len(aether.android.devices)}")
    print(f"Voice Mode: {'ENABLED' if config.wakeword_enabled else 'DISABLED'}")
    print("=" * 60)
    print("\nUse the configured local wake phrase or terminal interface; call mode skips wake words")
    print("Press Ctrl+C to exit\n")

    try:
        await aether.start_realtime()
    except KeyboardInterrupt:
        await aether.stop()


if __name__ == "__main__":
    asyncio.run(main())
