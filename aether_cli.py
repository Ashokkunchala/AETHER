#!/usr/bin/env python3
"""AETHER command line interface.

Three tiers of entry:

* ``aether robot`` - animated floating robot for the terminal (alias: ``aether tui``)
* ``aether ask``   - one-shot / interactive streamed replies (no server needed)
* ``aether laptop``/``aether android`` - direct device control with rich output
* ``aether serve`` - optional HTTP/WebSocket API backend for remote/mobile clients
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

sys.path.insert(0, str(Path(__file__).parent))


# Telugu/emoji replies must survive a non-UTF-8 console: on Windows a piped or
# redirected stdout defaults to cp1252, and Rich encodes through these very
# streams, so `aether ask -l te` would die mid-reply with UnicodeEncodeError.
def _force_utf8(stream: Any) -> None:
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is None:  # pragma: no cover - exotic streams
        return
    try:
        reconfigure(encoding="utf-8", errors="replace")
    except (ValueError, OSError):  # pragma: no cover - closed or frozen stream
        pass


for _stream in (sys.stdout, sys.stderr):
    _force_utf8(_stream)

# Load the repo .env into the process environment before any command reads
# os.getenv(...). Without this, `aether serve` mints a random
# AETHER_API_TOKEN/SECRET_KEY that then overrides the configured values in
# .env, because pydantic gives real environment variables priority over the
# .env file. Real environment variables still win (override=False).
try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent / ".env", override=False)
except ImportError:  # pragma: no cover - python-dotenv is a runtime dependency
    pass

app = typer.Typer(
    name="aether",
    help="AETHER Personal AI — floating robot, streaming assistant, laptop control, Android control.",
    invoke_without_command=True,
    pretty_exceptions_enable=False,
)


@app.callback()
def _default_entry(
    ctx: typer.Context,
    call: bool = typer.Option(False, "--call", help="Dial the live voice call on start."),
    no_laptop: bool = typer.Option(False, "--no-laptop", help="Hide the laptop gauge."),
) -> None:
    """Start the floating robot when no subcommand is supplied."""
    if ctx.invoked_subcommand is None:
        from aether.terminal.robot import run

        raise typer.Exit(code=run(laptop=not no_laptop, start_call=call))
android_app = typer.Typer(help="Control a connected Android phone over ADB.", no_args_is_help=True)
laptop_app = typer.Typer(help="Control this Windows laptop.", no_args_is_help=True)
briefing_app = typer.Typer(help="Scheduled daily briefings (local data only).", no_args_is_help=True)
memory_app = typer.Typer(help="Local document memory over your notes (read-only).", no_args_is_help=True)
app.add_typer(android_app, name="android")
app.add_typer(laptop_app, name="laptop")
app.add_typer(briefing_app, name="briefing")
app.add_typer(memory_app, name="memory")

console = Console()
err_console = Console(stderr=True)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _ok(result: Any) -> bool:
    return bool(isinstance(result, dict) and result.get("success"))


def _fail(result: Any) -> None:
    if isinstance(result, dict):
        err_console.print(f"[red]failed:[/red] {_brief(result.get('error') or result)}")
    else:
        err_console.print(f"[red]failed:[/red] {_brief(result)}")


def _brief(value: Any, limit: int = 160) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    text = text.replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _emit(result: Any, success: str, extra: str = "") -> None:
    if _ok(result):
        tail = f" [dim]{_brief(extra, 90)}[/dim]" if extra else ""
        console.print(f"[green]ok[/green] {success}{tail}")
        return
    _fail(result)


def _rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in ("items", "entries", "rows", "apps", "processes", "windows", "devices", "files"):
            if isinstance(payload.get(key), list):
                return _rows(payload[key])
    return []


def _lazy_laptop():
    from aether.control.laptop import LaptopController

    return LaptopController()


def _lazy_android():
    from aether.android_bridge.android import AndroidController

    return AndroidController()


def _table(title: str, columns: list[str], rows: list[list[str]]) -> Table:
    table = Table(title=title, header_style="bold cyan")
    for column in columns:
        table.add_column(column)
    for row in rows:
        table.add_row(*[("" if cell is None else str(cell)) for cell in row])
    return table


def _api_base() -> str:
    base = os.getenv("AETHER_API_URL", "http://127.0.0.1:8000").rstrip("/")
    parsed = urlparse(base)
    if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise typer.BadParameter("AETHER_API_URL must use HTTPS or point to localhost")
    return base


def _ensure_server_secret() -> None:
    """The backend refuses to boot without a 32+ char secret; mint a local one."""
    changed = False
    if not os.getenv("SECRET_KEY", "").strip():
        os.environ["SECRET_KEY"] = secrets.token_urlsafe(32)
        changed = True
    if not os.getenv("AETHER_API_TOKEN", "").strip():
        os.environ["AETHER_API_TOKEN"] = secrets.token_urlsafe(24)
        err_console.print(
            "[yellow]AETHER_API_TOKEN was not set — generated a random one for this process only.[/yellow]\n"
            "[dim]Put it in .env so API clients and the CLI chat stay authenticated.[/dim]"
        )
    if changed:
        err_console.print("[dim]SECRET_KEY was not set — generated an ephemeral one for this process.[/dim]")


# ---------------------------------------------------------------------------
# brain-backed commands
# ---------------------------------------------------------------------------
def _language_option_value(raw: str) -> str:
    """Validate a CLI language value against the Telugu/English-only policy."""
    from app.personality import UnsupportedLanguageError, normalize_language

    try:
        return normalize_language(raw)
    except UnsupportedLanguageError as exc:
        raise typer.BadParameter(str(exc)) from exc


def _language_prompt(language: str) -> str | None:
    """System overlay for a CLI turn; ``auto`` keeps the built-in default."""
    from app.personality import language_instruction

    return None if language == "auto" else language_instruction(language)


def _apply_lang_command(raw: str, current: str, console) -> str:
    """Handle ``/lang`` and ``/lang <en|te|auto>``; returns the new language."""
    from app.personality import UnsupportedLanguageError, normalize_language

    parts = raw.split(None, 1)
    if len(parts) == 1:
        console.print(f"[dim]Reply language: {current} (auto, en, te)[/dim]")
        return current
    try:
        updated = normalize_language(parts[1])
    except UnsupportedLanguageError as exc:
        console.print(f"[red]{exc}[/red]")
        return current
    console.print(f"[dim]Reply language set to {updated}.[/dim]")
    return updated


@app.command()
def ask(
    message: str = typer.Argument("", help="Question or instruction; omit for interactive mode."),
    model: str | None = typer.Option(None, "--model", "-m", help="Override the Gemini model."),
    history: bool = typer.Option(True, "--history/--no-history", help="Keep multi-turn context in interactive mode."),
    language: str = typer.Option(
        "auto",
        "--language",
        "-l",
        help="Reply language: auto (default), en (English) or te (Telugu).",
        callback=lambda value: _language_option_value(value) if value else "auto",
    ),
):
    """Ask AETHER directly (local tool loop, streams as it thinks)."""
    from aether.core.brain import AETHERBrain

    lang = language
    brain = AETHERBrain()
    if model:
        brain.model = model
    if not brain.configured:
        err_console.print(
            "[red]No AI provider configured[/red] — set GEMINI_API_KEY, OPENROUTER_API_KEY, "
            "or GROQ_API_KEY in .env"
        )
        raise typer.Exit(code=1)

    interactive = not message
    providers = ", ".join(brain.provider_candidates())
    console.print(
        Panel.fit(
            f"[bold cyan]AETHER[/bold cyan] · providers [magenta]{providers}[/magenta] · "
            f"model [magenta]{brain.active_model}[/magenta] · "
            f"[cyan]{len(brain.registry)}[/cyan] tools · "
            f"language [magenta]{lang}[/magenta]",
            border_style="cyan",
        )
    )

    while True:
        prompt = message or console.input("[bold green]You › [/]")
        message = None
        prompt = prompt.strip()
        if not prompt:
            continue
        if prompt.lower() in {"/quit", "/exit", "/q"}:
            break
        if prompt.lower() == "/lang" or prompt.lower().startswith("/lang "):
            lang = _apply_lang_command(prompt, lang, console)
            continue
        if prompt.lower() == "/clear":
            if hasattr(brain, "reset"):
                brain.reset()
            console.print("[dim]history cleared[/dim]")
            continue
        if prompt.lower() == "/help":
            console.print("[dim]/help /clear /lang [en|te|auto] /quit · Ctrl+C aborts a turn.[/dim]")
            continue

        buffer: list[str] = []
        if not history:
            brain.reset()
        console.print("[bold cyan]AETHER[/bold cyan]")
        try:
            ok = asyncio.run(_stream_reply(brain, prompt, buffer, _language_prompt(lang)))
        except KeyboardInterrupt:
            console.print("\n[yellow]stopped[/yellow]")
            continue
        if not interactive:
            # One-shot mode must report a failed turn to the shell (CI, scripts).
            raise typer.Exit(code=0 if ok else 1)


async def _cli_confirm(tool, args) -> bool:
    """Ask on the terminal before a tool that needs approval runs."""
    console.print(f"[yellow]AETHER wants to run[/yellow] [bold]{tool.name}[/bold] ({tool.risk.name} risk)")
    console.print(f"[dim]{args}[/dim]")
    return typer.confirm("Allow?", default=False)


async def _stream_reply(brain, prompt: str, buffer: list[str], extra_system: str | None = None) -> bool:
    """Stream one turn; return False when the brain reported an error event."""
    ok = True
    async for event in brain.ask(prompt, confirm=_cli_confirm, extra_system=extra_system):
        kind = event["type"]
        if kind == "text_delta":
            text = event["text"]
            buffer.append(text)
            console.print(text, end="", markup=False, soft_wrap=True)
        elif kind == "status":
            if event["message"] != "thinking":
                console.print(f"[dim]{event['message']}[/dim]")
        elif kind == "tool_start":
            args = _brief(event.get("args") or {}, 60)
            console.print(f"  [cyan]-> {event['tool']}[/cyan] [dim]{args}[/dim]")
        elif kind == "tool_end":
            mark = "green" if event.get("ok") else "red"
            console.print(f"  [{mark}]ok {event['tool']}[/{mark}] [dim]{_brief(event.get('summary', ''), 70)}[/dim]")
        elif kind == "tool_cancelled":
            console.print(f"  [yellow]x {event['tool']}[/yellow] [dim]cancelled[/dim]")
        elif kind == "error":
            ok = False
            console.print(f"\n[red]error:[/red] {event['error']}")
    console.print()
    return ok


def _run_robot(
    *,
    frames: int | None = None,
    fps: float = 20.0,
    ascii_mode: bool | None = None,
    color: bool | None = None,
    dump: bool = False,
    call: bool = False,
    laptop: bool = True,
) -> None:
    """Launch the animated floating robot (standard library animation)."""
    from aether.terminal.robot import run

    raise typer.Exit(
        code=run(
            frames=frames,
            fps=fps,
            ascii_mode=ascii_mode,
            color=color,
            dump=dump,
            laptop=laptop,
            start_call=call,
        )
    )


@app.command("command-center")
def command_center():
    """Open the cinematic AETHER terminal dashboard and interactive assistant."""
    from aether.terminal.command_center import run

    raise typer.Exit(code=run())


@app.command()
def robot(
    frames: int | None = typer.Option(
        None, "--frames", "-n", min=1, help="Render N frames then exit."
    ),
    fps: float = typer.Option(20.0, "--fps", min=1.0, max=60.0, help="Frames per second."),
    ascii_mode: bool = typer.Option(False, "--ascii", help="Force plain ASCII art."),
    unicode_mode: bool = typer.Option(False, "--unicode", help="Force Unicode box art."),
    no_color: bool = typer.Option(False, "--no-color", help="Disable ANSI colour."),
    dump: bool = typer.Option(False, "--dump", help="Print frames instead of redrawing."),
    call: bool = typer.Option(False, "--call", help="Dial the live voice call on start."),
    no_laptop: bool = typer.Option(False, "--no-laptop", help="Hide the laptop gauge."),
):
    """Launch the animated floating AETHER robot (the default command)."""
    if ascii_mode and unicode_mode:
        err_console.print("[red]Use only one of --ascii or --unicode.[/red]")
        raise typer.Exit(code=2)
    mode: bool | None = True if ascii_mode else False if unicode_mode else None
    _run_robot(
        frames=frames,
        fps=fps,
        ascii_mode=mode,
        color=False if no_color else None,
        dump=dump,
        call=call,
        laptop=not no_laptop,
    )


@app.command()
def tui(
    call: bool = typer.Option(False, "--call", help="Dial the live voice call on start."),
    no_laptop: bool = typer.Option(False, "--no-laptop", help="Hide the laptop gauge."),
):
    """Alias for ``aether robot`` (kept for backwards compatibility)."""
    _run_robot(call=call, laptop=not no_laptop)


@app.command()
def tools(
    category: str | None = typer.Argument(None, help="Category filter, e.g. 'audio', 'android'."),
    schema: bool = typer.Option(False, "--schema", help="Print the JSON schema for one tool."),
):
    """List every tool the assistant can call."""
    from aether.tools.builtin_tools import build_registry

    registry = build_registry()
    if schema:
        if not category:
            err_console.print("[red]usage:[/red] aether tools <tool_name> --schema")
            raise typer.Exit(code=2)
        tool = registry.get(category)
        if tool is None:
            err_console.print(f"[red]unknown tool:[/red] {category}")
            raise typer.Exit(code=2)
        console.print_json(json.dumps(tool.schema(), ensure_ascii=False))
        return

    if category:
        names = registry.names(category)
        console.print(f"[bold cyan]{category}[/bold cyan] ({len(names)})")
        for name in sorted(names):
            tool = registry.get(name)
            console.print(f"  {name:<34} [{tool.risk.name}] {tool.description}")
        return

    total = len(registry)
    console.print(Panel.fit(f"[bold cyan]{total}[/bold cyan] tools registered", border_style="cyan"))
    for cat, names in sorted(registry.categories().items()):
        console.print(f"  [bold]{cat:<14}[/bold] {len(names):>3}  [dim]{', '.join(sorted(names)[:4])}…[/dim]")


@app.command()
def status():
    """Show brain, laptop, phone and backend status in one view."""
    from aether.core.brain import AETHERBrain

    brain = AETHERBrain()
    table = Table(title="AETHER status", header_style="bold cyan")
    table.add_column("Component")
    table.add_column("State")
    table.add_column("Detail")

    table.add_row(
        "AI brain",
        "[green]ready[/green]" if brain.configured else "[red]no key[/red]",
        f"{', '.join(brain.provider_candidates()) or 'none'} · {brain.active_model} · "
        f"{len(brain.registry)} tools",
    )

    from aether.tools.builtin_tools import get_android, get_laptop

    laptop = get_laptop().status()
    if _ok(laptop):
        table.add_row(
            "Laptop",
            "[green]online[/green]",
            f"CPU {laptop.get('cpu_percent', 0):.0f}% · RAM {laptop.get('memory_percent', 0):.0f}% · "
            f"disk free {laptop.get('disk_free_gb')} GB",
        )
        if laptop.get("battery_percent") is not None:
            plug = "charging" if laptop.get("battery_plugged") else "discharging"
            table.add_row("Battery", "[green]ok[/green]", f"{laptop.get('battery_percent')}% ({plug})")
    else:
        table.add_row("Laptop", "[red]error[/red]", _brief(laptop.get("error", "unavailable"), 80))

    overview = get_android().overview()
    devices = _rows(overview)
    if devices:
        for dev in devices:
            table.add_row("Android", "[green]connected[/green]", _brief(dev, 80))
    else:
        table.add_row("Android", "[yellow]no device[/yellow]", "USB debugging off, or no phone attached")

    try:
        import httpx

        base = os.getenv("AETHER_API_URL", "http://127.0.0.1:8000").rstrip("/")
        with httpx.Client(timeout=2.0) as client:
            response = client.get(f"{base}/health")
            table.add_row("HTTP backend", "[green]up[/green]", f"{base} ({response.status_code})")
    except Exception:
        table.add_row("HTTP backend", "[dim]down[/dim]", "run 'aether serve' to start it")

    console.print(table)


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", help="Bind address."),
    port: int = typer.Option(8000, help="Port."),
    reload: bool = typer.Option(False, "--reload", help="Auto-reload on code changes."),
):
    """Start the optional HTTP + WebSocket API backend (remote/mobile clients; no browser UI)."""
    _ensure_server_secret()
    import uvicorn

    console.print(Panel.fit(
        f"[bold cyan]AETHER[/bold cyan] API backend on [green]http://{host}:{port}[/green]\n"
        f"Docs: http://{host}:{port}/docs · WS: ws://{host}:{port}/ws",
        border_style="cyan",
    ))
    uvicorn.run("app.main_enhanced:app", host=host, port=port, reload=reload, log_level="info")


@app.command()
def chat(
    message: str = typer.Argument(None, help="Optional first message; omit for interactive chat"),
    language: str = typer.Option(
        "auto",
        "--language",
        "-l",
        help="Reply language: auto (default), en (English) or te (Telugu).",
        callback=lambda value: _language_option_value(value) if value else "auto",
    ),
):
    """Chat against the HTTP backend (requires 'aether serve' and AETHER_API_TOKEN)."""
    import httpx

    lang = language
    token = os.getenv("AETHER_API_TOKEN", "").strip()
    if not token:
        raise typer.BadParameter("Set AETHER_API_TOKEN in .env before starting terminal chat")
    try:
        base = _api_base()
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc

    history: list[dict[str, str]] = []
    interactive = message is None
    console.print(Panel.fit(f"[bold cyan]AETHER[/bold cyan] · Backend chat · language [magenta]{lang}[/magenta]", border_style="cyan"))
    console.print(f"[dim]Backend: {base} · /help for commands · /quit to exit[/dim]")
    with httpx.Client(timeout=httpx.Timeout(120, connect=10)) as client:
        while True:
            prompt = message if message is not None else console.input("[bold green]You › [/]")
            message = None
            prompt = prompt.strip()
            if not prompt:
                continue
            if prompt.lower() in {"/quit", "/exit"}:
                break
            if prompt.lower() == "/clear":
                history.clear()
                console.clear()
                console.print("[dim]Backend conversation cleared.[/dim]")
                continue
            if prompt.lower() == "/lang" or prompt.lower().startswith("/lang "):
                lang = _apply_lang_command(prompt, lang, console)
                continue
            if prompt.lower() == "/help":
                console.print("[dim]/help  /clear  /lang [en|te|auto]  /quit · History lives in this process only.[/dim]")
                continue
            try:
                with client.stream(
                    "POST",
                    f"{base}/api/chat/stream",
                    headers={"Authorization": f"Bearer {token}"},
                    json={"message": prompt, "history": history[-20:], "language": lang},
                ) as response:
                    if response.status_code >= 400:
                        try:
                            detail = response.json().get("detail", "Request failed")
                        except (ValueError, AttributeError):
                            detail = response.read().decode("utf-8", errors="replace")
                        raise RuntimeError(f"HTTP {response.status_code}: {detail}")
                    chunks: list[str] = []
                    console.print("[bold cyan]AETHER[/bold cyan] ", end="")
                    for line in response.iter_lines():
                        if not line.startswith("data: "):
                            continue
                        event = json.loads(line[6:])
                        if event.get("error"):
                            raise RuntimeError(event["error"])
                        if event.get("text"):
                            chunks.append(event["text"])
                            console.print(event["text"], end="", markup=False, soft_wrap=True)
                        if event.get("done"):
                            break
                    console.print()
                answer = "".join(chunks)
                if answer:
                    history.extend([{"role": "user", "content": prompt}, {"role": "model", "content": answer}])
                    history = history[-40:]
                if not interactive:
                    break
            except (httpx.HTTPError, RuntimeError, ValueError) as exc:
                console.print(f"[red]Chat failed:[/red] {exc}")
                if interactive:
                    continue
                raise typer.Exit(code=1) from exc


@app.command()
def start():
    """Start AETHER with the configured local wake detector, Gemini Live and tools."""
    _launch_voice(call_mode=False)


@app.command()
def call():
    """Answer a live voice call: speak immediately, no wake word, hang up with Ctrl+C."""
    _launch_voice(call_mode=True)


def _launch_voice(*, call_mode: bool) -> None:
    """Shared preflight and launcher for ``aether start`` and ``aether call``."""
    from aether.config.settings import config
    from aether.terminal.voice import missing_voice_packages

    if not config.gemini_api_key.strip():
        err_console.print(
            "[red]GEMINI_API_KEY is not set[/red] — add it to .env, then try again."
        )
        raise typer.Exit(code=1)

    missing = missing_voice_packages()
    if missing:
        err_console.print(
            "[red]Voice stack is not installed[/red] — missing: "
            + ", ".join(missing)
            + ".\nThe wake word, microphone loop and VAD run locally and need these packages. "
            "Install them with: [bold]pip install -r requirements-voice.txt[/bold] "
            "(prebuilt Windows wheels; on Linux also install libportaudio2). "
            "The floating 'aether' robot and typed 'aether ask' mode work without them."
        )
        raise typer.Exit(code=1)

    if call_mode:
        console.print(
            Panel.fit(
                "[bold cyan]AETHER[/bold cyan] live voice call\n"
                f"model [magenta]{config.gemini_live_model}[/magenta] · "
                f"voice [magenta]{config.gemini_live_voice}[/magenta] · "
                "[magenta]no wake word[/magenta]\n"
                "[dim]Speak any time — Ctrl+C hangs up[/dim]",
                border_style="cyan",
            )
        )
    else:
        console.print(
            Panel.fit(
                "[bold cyan]AETHER[/bold cyan] realtime voice\n"
                f"model [magenta]{config.gemini_live_model}[/magenta] · "
                f"voice [magenta]{config.gemini_live_voice}[/magenta] · "
                "local wake detector [magenta]legacy aether model[/magenta] · "
                f"idle timeout [magenta]{config.awake_timeout_seconds:g}s[/magenta]\n"
                "[dim]Ctrl+C shuts AETHER down[/dim]",
                border_style="cyan",
            )
        )
    asyncio.run(start_realtime(call_mode=call_mode))


def _voice_event_printer(kind: str, payload: dict) -> None:
    """Render realtime voice events in the terminal."""
    if kind == "ready":
        tools = payload.get("tools", 0)
        if payload.get("call_mode"):
            console.print(
                f"[green]ok[/green] microphone online · "
                f"[cyan]{tools}[/cyan] voice tools · [bold]call mode[/bold] — speak any time"
            )
        else:
            console.print(
                f"[green]ok[/green] microphone online · "
                f"[cyan]{tools}[/cyan] voice tools · use the configured local wake phrase (legacy model)"
            )
    elif kind == "live_ready":
        console.print(f"[green]ok[/green] Gemini Live session open ([dim]{payload.get('model')}[/dim])")
    elif kind == "wake":
        if payload.get("mode") == "call":
            console.print("[bold yellow]*[/bold yellow] [bold]Call live[/bold] — go ahead")
        else:
            console.print("[bold yellow]*[/bold yellow] [bold]AETHER is awake[/bold] — go ahead")
    elif kind == "transcript":
        if payload.get("source") == "user":
            console.print(f"[bold green]You ›[/bold green] {payload.get('text', '')}")
        else:
            console.print(f"[bold cyan]AETHER ›[/bold cyan] {payload.get('text', '')}")
    elif kind == "text":
        console.print(f"[bold cyan]AETHER ›[/bold cyan] {payload.get('text', '')}")
    elif kind == "tool":
        result = payload.get("result") or {}
        mark = "green" if result.get("success") else "red"
        summary = result.get("message") or result.get("error") or ""
        console.print(
            f"  [{mark}]-> {payload.get('name')}[/{mark}] "
            f"[dim]{_brief(payload.get('args') or {}, 60)} · {_brief(str(summary), 70)}[/dim]"
        )
    elif kind == "interrupted":
        console.print("  [dim]interrupted (barge-in)[/dim]")
    elif kind == "turn_complete":
        console.print("[dim]—[/dim]")
    elif kind == "sleep":
        console.print("[dim]back to sleep - use the configured local wake phrase[/dim]")
    elif kind == "error":
        console.print(f"[red]![/red] {payload.get('message', 'voice error')}")


async def start_realtime(call_mode: bool = False):
    import logging

    from aether.core.aether_unified import AETHERUnified

    for name in ("aether", "aether.agent", "aether.wakeword", "aether.gemini_live"):
        logging.getLogger(name).setLevel(logging.INFO)
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(name)s %(levelname)s %(message)s",
            datefmt="%H:%M:%S",
        )

    aether = AETHERUnified(on_event=_voice_event_printer)
    try:
        await aether.initialize()
    except Exception as exc:
        err_console.print(f"[red]Startup failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    console.print("[green]ok[/green] All systems online")
    try:
        await aether.start_realtime(call_mode=call_mode)
    except KeyboardInterrupt:
        pass
    finally:
        await aether.stop()
    console.print("\n[red]AETHER shut down[/red]")



# ---------------------------------------------------------------------------
# owner-approved desktop abilities (apps, read-only Gmail)
# ---------------------------------------------------------------------------
@app.command("setup-apps")
def setup_apps_command():
    """One-time: approve the installed apps (Chrome, Edge, VS Code, Notepad...) AETHER may open."""
    from aether.desktop_abilities import setup_apps

    def ask(app_id: str, info: dict) -> bool:
        console.print(f"[cyan]{app_id}[/cyan] -> {info['executable']}")
        return typer.confirm(f"Allow AETHER to open {app_id}?", default=False)

    result = setup_apps(ask)
    console.print(f"Found: {', '.join(result['found']) or 'nothing'}")
    console.print(f"Approved now: {', '.join(result['approved']) or 'nothing'}  ({result['file']})")
    if result["approved"]:
        console.print("Voice 'open <app>' now works for the approved apps. Re-run this after an app updates.")
    else:
        console.print("Nothing approved, so voice cannot open apps yet. Re-run when ready.")


@app.command("gmail-signin")
def gmail_signin_command():
    """Sign in to Google in your own browser so AETHER can read email (read-only)."""
    from aether.desktop_abilities import gmail_sign_in

    console.print("A browser tab will open. Sign in and allow read-only Gmail access.")
    result = gmail_sign_in()
    if result.get("success"):
        console.print(f"[green]{result['message']}[/green]")
    else:
        err_console.print(f"[red]{result.get('error')}[/red]")
        raise typer.Exit(code=1)


@app.command("gmail-signout")
def gmail_signout_command():
    """Remove the local Gmail token."""
    from aether.desktop_abilities import gmail_sign_out

    console.print(gmail_sign_out()["message"])


@app.command("setup-live-cloud")
def setup_live_cloud_command():
    """One-time local opt-in for ONE exact real EC2 start/stop or Kubernetes scale target.

    Writes only a local file; every live action still needs your typed approval on
    this terminal within 120 seconds, and your own AWS profile or kubeconfig.
    """
    from aether.devops.live_setup import setup_live_cloud

    if not sys.stdin.isatty():
        err_console.print("[red]Run this on your own interactive terminal.[/red]")
        raise typer.Exit(code=1)
    try:
        result = setup_live_cloud(
            lambda prompt: typer.prompt(prompt, default="", show_default=False),
            lambda prompt: typer.confirm(prompt, default=False),
        )
    except ValueError as exc:
        err_console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    if not result["completed"]:
        console.print(f"[yellow]Not written:[/yellow] {result['reason']}")
        raise typer.Exit(code=1)
    console.print(f"[green]Local opt-in written.[/green] Scope digest: {result['digest']}")
    for step in result["steps"]:
        console.print(step)


@app.command("browser-login")
def browser_login_command(url: str):
    """Sign in YOURSELF in a visible browser window so approved signed-in page reads can use the local profile.

    Requires AETHER_BROWSER_ENABLED=1 and AETHER_BROWSER_HOSTS (exact allowlist).
    AETHER never reads, stores or types your credentials.
    """
    from aether.profile_browser import profile_login, profile_login_preview

    if not sys.stdin.isatty():
        err_console.print("[red]Run this on your own interactive terminal.[/red]")
        raise typer.Exit(code=1)
    try:
        preview = profile_login_preview(url)
    except ValueError as exc:
        err_console.print(f"[red]{exc}[/red]")
        err_console.print("Set AETHER_BROWSER_ENABLED=1 and AETHER_BROWSER_HOSTS=host1,host2 first (see docs/SIGNED-IN-BROWSING.md).")
        raise typer.Exit(code=1) from exc
    console.print(preview["notice"])
    if typer.prompt("Type I SIGN IN MYSELF to open the window", default="", show_default=False) != "I SIGN IN MYSELF":
        raise typer.Exit(code=1)
    result = asyncio.run(profile_login(url))
    console.print(f"[green]{result['notice']}[/green]")

# ---------------------------------------------------------------------------
# laptop group
# ---------------------------------------------------------------------------
@laptop_app.command("status")
def laptop_status():
    """CPU, memory, disk, battery, GPU and OS summary."""
    result = _lazy_laptop().status()
    if not _ok(result):
        return _fail(result)
    table = _table(
        "Laptop",
        ["Metric", "Value"],
        [[k.replace("_", " ").title(), str(v)] for k, v in result.items() if k != "success"],
    )
    console.print(table)


@laptop_app.command("open")
def laptop_open(app_name: str):
    """Launch an application by name."""
    _emit(_lazy_laptop().open_app(app_name), f"launched {app_name}")


@laptop_app.command("apps")
def laptop_apps(query: str = typer.Argument("", help="Search filter; empty lists everything.")):
    """Search installed applications."""
    result = _lazy_laptop().search_apps(query) if query else _lazy_laptop().list_running_apps()
    rows = _rows(result)
    if not rows and not _ok(result):
        return _fail(result)
    console.print(_table(f"Apps {query!r}".strip(), ["Name", "Path"], [[r.get("name"), r.get("path")] for r in rows]))


@laptop_app.command("volume")
def laptop_volume(level: int | None = typer.Argument(None, help="0-100; omit to print current.")):
    """Get or set the system volume."""
    ctrl = _lazy_laptop()
    if level is None:
        result = ctrl.get_volume()
        if not _ok(result):
            return _fail(result)
        console.print(f"[cyan]volume[/cyan] {result.get('volume')}%  muted={result.get('muted')}")
        return
    _emit(ctrl.set_volume(level), f"volume set to {level}%")


@laptop_app.command("mute")
def laptop_mute(
    on: bool = typer.Option(
        True, "--mute/--no-mute", help="Mute the system audio; --no-mute unmutes."
    ),
):
    """Mute or unmute the system audio."""
    _emit(_lazy_laptop().set_mute(on), "muted" if on else "unmuted")


@laptop_app.command("windows")
def laptop_windows():
    """List top-level windows."""
    rows = _rows(_lazy_laptop().list_windows())
    console.print(_table("Windows", ["Handle", "Title"], [[r.get("handle"), r.get("title")] for r in rows]))


@laptop_app.command("focus")
def laptop_focus(title: str):
    """Focus a window whose title contains this text."""
    _emit(_lazy_laptop().focus_window(title), f"focused {title}")


@laptop_app.command("screenshot")
def laptop_screenshot(path: str | None = typer.Argument(None)):
    """Capture the screen to a PNG."""
    result = _lazy_laptop().screenshot(path)
    if _ok(result):
        console.print(f"[green]ok[/green] screenshot saved: {result.get('file')}")
    else:
        _fail(result)


@laptop_app.command("processes")
def laptop_processes(query: str = typer.Argument("", help="Filter by name.")):
    """List running processes."""
    rows = _rows(_lazy_laptop().list_processes(query) if query else _lazy_laptop().list_processes())
    console.print(_table("Processes", ["PID", "Name", "CPU%", "MEM MB"],
                         [[r.get("pid"), r.get("name"), r.get("cpu_percent"), r.get("memory_mb")] for r in rows[:60]]))


@laptop_app.command("kill")
def laptop_kill(name: str, force: bool = typer.Option(False, "--force", help="Also try a hard kill.")):
    """Terminate processes matching this name (critical processes are refused)."""
    _emit(_lazy_laptop().kill_process(name, force=force), f"killed {name}")


@laptop_app.command("shell")
def laptop_shell(command: str, yes: bool = typer.Option(False, "--yes", help="Skip confirmation.")):
    """Run a shell command with AETHER's safe/confirm/blocked guardrails."""
    ctrl = _lazy_laptop()
    level = ctrl.classify_shell(command)
    if level == "blocked":
        err_console.print(f"[red]blocked:[/red] {command!r} matches a refused pattern")
        raise typer.Exit(code=1)
    if level == "confirm" and not yes:
        if not typer.confirm(f"Run {command!r}?", default=False):
            console.print("[yellow]cancelled[/yellow]")
            raise typer.Exit()
    _emit(ctrl.run_shell(command), "command ran")


@laptop_app.command("lock")
def laptop_lock():
    """Lock the workstation immediately."""
    _emit(_lazy_laptop().lock(), "locked")


@laptop_app.command("shutdown")
def laptop_shutdown(delay: int = typer.Option(10, help="Seconds until shutdown.")):
    """Schedule Windows shutdown (asks first, cancellable)."""
    if not typer.confirm(f"Schedule Windows shutdown in {delay} seconds?", default=False):
        raise typer.Exit()
    _emit(_lazy_laptop().shutdown(delay), f"shutting down in {delay}s")


@laptop_app.command("restart")
def laptop_restart(delay: int = typer.Option(10, help="Seconds until restart.")):
    """Schedule Windows restart (asks first, cancellable)."""
    if not typer.confirm(f"Schedule Windows restart in {delay} seconds?", default=False):
        raise typer.Exit()
    _emit(_lazy_laptop().restart(delay), f"restarting in {delay}s")


@laptop_app.command("clipboard")
def laptop_clipboard(text: str | None = typer.Argument(None, help="Text to copy; omit to read.")):
    """Read or write the Windows clipboard."""
    ctrl = _lazy_laptop()
    if text is None:
        result = ctrl.get_clipboard()
        if _ok(result):
            console.print(result.get("text", ""))
        else:
            _fail(result)
    else:
        _emit(ctrl.set_clipboard(text), "copied to clipboard")


@laptop_app.command("network")
def laptop_network():
    """Local IP, public IP, Wi-Fi and listening ports."""
    ctrl = _lazy_laptop()
    payload = {
        "local_ip": ctrl.local_ip(),
        "public_ip": ctrl.public_ip(),
        "wifi": ctrl.current_wifi(),
        "listening": ctrl.listening_ports(),
    }
    console.print_json(json.dumps(payload, ensure_ascii=False, default=str))


# ---------------------------------------------------------------------------
# android group
# ---------------------------------------------------------------------------
@android_app.command("devices")
def android_devices():
    """List attached devices."""
    ctrl = _lazy_android()
    devices = ctrl.refresh_devices()
    if not devices:
        console.print("[yellow]No Android devices connected.[/yellow]")
        console.print("[dim]Enable USB debugging, plug the phone in, then: aether android setup[/dim]")
        raise typer.Exit()
    console.print(_table("Android devices", ["Serial", "State"], [[d, "connected"] for d in devices]))


@android_app.command("setup")
def android_setup():
    """One-shot provisioning: find/install ADB, grant permissions, verify the device."""
    console.print("[cyan]Provisioning Android bridge…[/cyan]")
    result = asyncio.run(_lazy_android().setup())
    if _ok(result):
        console.print(f"[green]ok[/green] {result.get('summary', 'setup complete')}")
        for step in result.get("steps", []):
            console.print(f"  [dim]{step}[/dim]")
    else:
        _fail(result)


@android_app.command("battery")
def android_battery():
    """Battery level, status, temperature of the phone."""
    ctrl = _lazy_android()
    console.print_json(json.dumps(ctrl.battery(), ensure_ascii=False, default=str))


@android_app.command("apps")
def android_apps(query: str = typer.Argument("", help="Package/name filter.")):
    """List or search installed phone apps."""
    ctrl = _lazy_android()
    rows = _rows(ctrl.search_apps(query) if query else ctrl.list_apps())
    console.print(_table(f"Phone apps {query!r}".strip(), ["Package", "Label"],
                         [[r.get("package") or r.get("name"), r.get("label") or r.get("name")] for r in rows[:80]]))


@android_app.command("launch")
def android_launch(package: str):
    """Launch an app by package name."""
    _emit(_lazy_android().launch_app(package), f"launched {package}")


@android_app.command("screenshot")
def android_screenshot(path: str = typer.Argument("android.png")):
    """Capture the phone screen."""
    result = _lazy_android().screenshot(path)
    if _ok(result):
        console.print(f"[green]ok[/green] saved {result.get('file', path)}")
    else:
        _fail(result)


@android_app.command("tap")
def android_tap(x: int, y: int):
    """Tap screen coordinates."""
    _emit(_lazy_android().tap(x, y), f"tapped ({x},{y})")


@android_app.command("swipe")
def android_swipe(
    x1: int, y1: int, x2: int, y2: int, duration: int = typer.Option(300, help="Swipe duration in ms.")
):
    """Swipe between two screen coordinates."""
    _emit(_lazy_android().swipe(x1, y1, x2, y2, duration), f"swiped ({x1},{y1}) -> ({x2},{y2})")


@android_app.command("type")
def android_type(text: str):
    """Type text into the focused field."""
    _emit(_lazy_android().type_text(text), "typed")


@android_app.command("key")
def android_key(key: str):
    """Press a key alias (home, back, volume_up, power, enter …)."""
    _emit(_lazy_android().press_key(key), f"pressed {key}")


@android_app.command("sms")
def android_sms(number: str, body: str):
    """Send an SMS (requires the messaging permission granted during setup)."""
    if not typer.confirm(f"Send SMS to {number}?", default=False):
        raise typer.Exit()
    result = _lazy_android().send_sms(number, message=body)
    if _ok(result):
        console.print("[green]ok[/green] sms handed to the messaging app")
        if result.get("note"):
            console.print(f"[dim]{result['note']}[/dim]")
    else:
        _fail(result)


@android_app.command("notifications")
def android_notifications(panel: bool = typer.Option(False, "--panel", help="Open the shade instead of listing.")):
    """Read the notification shade, or open it on the phone."""
    ctrl = _lazy_android()
    result = ctrl.open_notifications() if panel else ctrl.recent_notifications()
    if _ok(result):
        if panel:
            console.print("[green]ok[/green] notification shade opened")
        else:
            notes = result.get("notifications") or result.get("items") or []
            if not notes:
                console.print("[dim]no notifications[/dim]")
            else:
                console.print(_table("Notifications", ["App", "Text"],
                                     [[n.get("package") or n.get("app"), n.get("text") or n.get("title")] for n in notes]))
    else:
        _fail(result)


@android_app.command("install")
def android_install(apk_path: str):
    """Install an APK file from this computer."""
    _emit(_lazy_android().install_app(apk_path), f"installed {apk_path}")


@android_app.command("pull")
def android_pull(remote: str, local: str):
    """Copy a file off the phone."""
    _emit(_lazy_android().pull_file(remote, local), f"pulled {remote} -> {local}")


@android_app.command("push")
def android_push(local: str, remote: str):
    """Copy a file onto the phone."""
    _emit(_lazy_android().push_file(local, remote), f"pushed {local} -> {remote}")



# ---------------------------------------------------------------------------
# doctor, briefing and memory
# ---------------------------------------------------------------------------
@app.command()
def doctor():
    """Check the whole local stack: model key, voice, audio, Android, storage, scheduler."""
    from aether.doctor import run_checks

    report = run_checks()
    rows = []
    for check in report.checks:
        mark = "[green]ok[/green]" if check.ok else ("[red]FAIL[/red]" if check.critical else "[yellow]warn[/yellow]")
        rows.append([check.name, mark, check.detail])
    console.print(_table("AETHER doctor", ["check", "status", "detail"], rows))
    if not report.ok:
        err_console.print("[red]Some critical checks failed - fix the FAIL rows above.[/red]")
        raise typer.Exit(code=1)


def _lazy_scheduler():
    from aether import ownership
    from aether.briefing_schedule import BriefingScheduler

    return BriefingScheduler(ownership=ownership.default_store())


@briefing_app.command("now")
def briefing_now():
    """Show today's briefing right now."""
    scheduler = _lazy_scheduler()
    latest = scheduler.latest()
    console.print(scheduler.store.briefing(scheduler.ownership.list() if scheduler.ownership else [])["summary"])
    if latest:
        console.print(f"[dim]last scheduled run: {latest['ran_at']} ({latest['status']})[/dim]")


@briefing_app.command("schedule")
def briefing_schedule(
    at: str = typer.Option("07:30", "--at", help="Local time, 24-hour HH:MM."),
    tz: str = typer.Option("", "--tz", help="IANA timezone like Asia/Calcutta; empty = system."),
    name: str = typer.Option("daily", "--name", help="Schedule name."),
):
    """Schedule the daily briefing. Persistent, survives restarts, never sends anything."""
    try:
        job = _lazy_scheduler().set_daily(name, at, tz)
    except ValueError as exc:
        err_console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]ok[/green] {job['name']}: daily at {job['time_of_day']} ({job['timezone']})")
    console.print(_lazy_scheduler().next_run_text(name))


@briefing_app.command("status")
def briefing_status():
    """Show briefing schedules, next runs and history."""
    scheduler = _lazy_scheduler()
    status = scheduler.status()
    if not status["jobs"]:
        console.print("No briefing scheduled - run: aether briefing schedule")
    for line in status["next"] or ["all schedules disabled"]:
        console.print(line)
    for row in scheduler.history(limit=7):
        console.print(f"[dim]{row['local_date']} {row['status']}: {row['summary'][:100]}[/dim]")


@briefing_app.command("cancel")
def briefing_cancel(name: str = typer.Option("daily", "--name")):
    """Cancel a scheduled briefing (history is kept)."""
    try:
        _lazy_scheduler().cancel(name)
    except ValueError as exc:
        err_console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]ok[/green] cancelled {name}")


@briefing_app.command("run-due")
def briefing_run_due():
    """Generate any briefings whose scheduled time has passed (call on startup / hourly)."""
    outcomes = _lazy_scheduler().run_due()
    if not outcomes:
        console.print("nothing due")
    for outcome in outcomes:
        console.print(f"{outcome['name']}: {outcome['status']}")
        if outcome["summary"]:
            console.print(outcome["summary"])


def _lazy_memory():
    from aether.memory.doc_memory import DocMemory

    return DocMemory()


@memory_app.command("add")
def memory_add(folder: str):
    """Opt a notes/docs folder into local memory (read-only indexing)."""
    try:
        result = _lazy_memory().add_root(folder)
    except (ValueError, RuntimeError) as exc:
        err_console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]ok[/green] indexed {result['added']} docs from {result['root']}")


@memory_app.command("search")
def memory_search(query: str, limit: int = 5):
    """Search indexed notes; every result shows its source file and line."""
    result = _lazy_memory().search(query, limit)
    if not result["results"]:
        console.print("no matches - add folders with: aether memory add <folder>")
    for hit in result["results"]:
        console.print(f"[cyan]{hit['citation']}[/cyan]  {hit['title']}")
        console.print(f"  {hit['snippet']}")


@memory_app.command("list")
def memory_list():
    """List folders opted into memory."""
    rows = [[r["path"], str(r["docs"])] for r in _lazy_memory().list_roots()]
    console.print(_table("Indexed folders", ["folder", "docs"], rows) if rows else "nothing indexed yet")


@memory_app.command("reindex")
def memory_reindex():
    """Re-scan indexed folders for new, changed or deleted notes."""
    console.print(_lazy_memory().reindex())


@memory_app.command("forget")
def memory_forget(folder: str):
    """Remove a folder from memory (files are never touched)."""
    console.print(_lazy_memory().remove_root(folder))


if __name__ == "__main__":
    app()
