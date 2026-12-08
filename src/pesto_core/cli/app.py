"""Interactive REPL for pesto-core."""

from __future__ import annotations

import asyncio

from loguru import logger
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ._config import (
    CREDENTIAL_KEYS,
    get_credential_status,
    load_credentials,
    set_credential,
)
from ._context import build_memory_base

_BANNER = r"""
  [bold cyan] _ _ _   _            [/bold cyan]
  [bold cyan]| (_) |_(_) ___ __ _  [/bold cyan]
  [bold cyan]| | |  _| |/ _/ _` | [/bold cyan]
  [bold cyan]| | | | | | (_| (_| | [/bold cyan]
  [bold cyan]|_|_|_| |_|\___\__,_| [/bold cyan]

  [dim]Human memory for AI agents[/dim]
"""

_HELP_TEXT = """\
[bold]Commands[/bold]

  [green]/add[/green] [dim]<text>[/dim]          Store a memory
  [green]/memories[/green]           List all stored memories
  [green]/memories rf[/green]        Show full reference frame per memory
  [green]/clear[/green]              Delete all memories
  [green]/tenant[/green] [dim]<name>[/dim]       Switch tenant (rebuilds session)
  [green]/agent[/green] [dim]<name>[/dim]        Switch agent (rebuilds session)
  [green]/config[/green]             Show credential status
  [green]/config set[/green] [dim]<K> <V>[/dim]  Save a credential
  [green]/help[/green]               Show this message
  [green]/quit[/green]               Exit the REPL

[bold]Search[/bold]

  Type any text to search memories (top 5).

[bold]Configuration[/bold]

  [yellow]DATABASE_URL[/yellow]       Postgres connection string
  [yellow]PESTO_LLM_BASE_URL[/yellow] Local model endpoint (with /v1)
  [yellow]PESTO_LLM_MODEL[/yellow]    Model loaded by your local runtime
  [yellow]PESTO_TENANT_ID[/yellow]   Tenant identifier (default: "default")
  [yellow]PESTO_AGENT_ID[/yellow]    Agent identifier (default: "default")

  Set via env, [dim].env[/dim], or [green]/config set[/green]."""


def _print_help(console: Console) -> None:
    console.print()
    console.print(
        Panel(
            _HELP_TEXT,
            title="[bold]pesto help[/bold]",
            border_style="cyan",
            padding=(1, 2),
        )
    )


def _print_config(console: Console) -> None:
    table = Table(title="Credentials", border_style="cyan", show_lines=False)
    table.add_column("Variable", style="yellow")
    table.add_column("Source", style="dim")
    table.add_column("Value")
    for key, source, masked in get_credential_status():
        if source:
            table.add_row(key, source, masked)
        else:
            table.add_row(key, "[dim]not set[/dim]", "[dim]—[/dim]")
    console.print()
    console.print(table)
    console.print()


async def _handle_add(base, console: Console, args: str) -> None:
    if not args:
        console.print("  [yellow]Usage:[/yellow] /add <text>")
        return
    await base.add(args)
    # Single-user REPL: drain the write pipeline so an immediate search
    # finds the memory (read-your-writes).
    await base.flush()
    console.print()
    console.print(
        Panel(
            f"[green]{args}[/green]",
            title="[bold green]Memory added[/bold green]",
            border_style="green",
            padding=(0, 2),
        )
    )
    console.print()


async def _handle_search(base, console: Console, query: str) -> None:
    results = await base.retrieve(query, top_k=5)
    console.print()
    if not results:
        console.print("  [dim]No memories found.[/dim]")
    else:
        table = Table(
            title=f'Results for "[italic]{query}[/italic]"',
            border_style="cyan",
            show_lines=False,
            padding=(0, 1),
        )
        table.add_column("#", style="bold cyan", width=3, justify="right")
        table.add_column("Memory")
        for i, action in enumerate(results, 1):
            table.add_row(str(i), action)
        console.print(table)
    console.print()


def _join_values(values: list[str]) -> str:
    """Join a list of RF domain values for display."""
    return ", ".join(values) if values else "—"


async def _handle_memories(
    store, tenant_id: str, console: Console, *, show_rf: bool = False
) -> None:
    action_ids = await store.list_action_ids(tenant_id)
    console.print()
    if not action_ids:
        console.print("  [dim]No memories stored.[/dim]")
        console.print()
        return

    subgraphs = await store.get_action_subgraphs(tenant_id, action_ids)

    if show_rf:
        for i, sg in enumerate(subgraphs, 1):
            rf_table = Table(
                show_header=False, border_style="dim", padding=(0, 1), expand=True
            )
            rf_table.add_column("Key", style="yellow", width=20)
            rf_table.add_column("Value")
            rf_table.add_row("Field", sg.get("field", "") or "—")
            rf_table.add_row("Goals", _join_values(sg.get("goals", [])))
            rf_table.add_row("Entities", _join_values(sg.get("entities", [])))
            rf_table.add_row(
                "Emotional Valence", _join_values(sg.get("emotional_valence", []))
            )
            rf_table.add_row(
                "Temporal Scope", _join_values(sg.get("temporal_scope", []))
            )
            rf_table.add_row("Constraints", _join_values(sg.get("constraints", [])))
            console.print(
                Panel(
                    rf_table,
                    title=f"[bold cyan]#{i}[/bold cyan]  {sg['action_text']}",
                    border_style="cyan",
                    padding=(0, 1),
                )
            )
    else:
        table = Table(
            title="Stored Memories",
            border_style="cyan",
            show_lines=False,
            padding=(0, 1),
        )
        table.add_column("#", style="bold cyan", width=3, justify="right")
        table.add_column("Action")
        table.add_column("Field", style="dim")
        table.add_column("Goals", style="dim")
        table.add_column("Entities", style="dim")
        table.add_column("Emot. Valence", style="dim")
        table.add_column("Temporal", style="dim")
        table.add_column("Constraints", style="dim")
        for i, sg in enumerate(subgraphs, 1):
            table.add_row(
                str(i),
                sg["action_text"],
                sg.get("field", "") or "—",
                _join_values(sg.get("goals", [])),
                _join_values(sg.get("entities", [])),
                _join_values(sg.get("emotional_valence", [])),
                _join_values(sg.get("temporal_scope", [])),
                _join_values(sg.get("constraints", [])),
            )
        console.print(table)
    console.print()


def _handle_config_set(console: Console, args: str) -> None:
    parts = args.split(None, 1)
    if len(parts) < 2:
        console.print("  [yellow]Usage:[/yellow] /config set <KEY> <VALUE>")
        return
    key, value = parts
    key = key.upper()
    if key not in CREDENTIAL_KEYS:
        console.print(f"  [yellow]Unknown key:[/yellow] {key}")
        console.print(f"  Valid keys: {', '.join(CREDENTIAL_KEYS)}")
        return
    set_credential(key, value)
    console.print(f"  [green]Saved[/green] {key} to ~/.config/pesto/credentials")


async def _handle_clear(store, tenant_id: str, console: Console) -> None:
    console.print()
    console.print(
        "  [bold red]This will permanently delete all your memories.[/bold red]"
    )
    try:
        answer = console.input("  Are you sure? [dim](yes/no)[/dim] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        console.print("\n  [dim]Cancelled.[/dim]")
        return
    if answer in ("yes", "y"):
        count = await store.delete_all_memories(tenant_id=tenant_id)
        console.print(f"  [red]Deleted {count} memories.[/red]")
    else:
        console.print("  [dim]Cancelled.[/dim]")
    console.print()


async def _repl(base, store, tenant_id: str, console: Console) -> None:
    """Interactive loop. Drains the live base's write pipeline on exit
    (`base` is rebound by /tenant and /agent, so the finally sees the
    current one)."""
    import os

    from ..memory_base import MemoryBase

    while True:
        try:
            user_input = console.input("[bold cyan]pesto>[/bold cyan] ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n  [dim]Goodbye![/dim]")
            break

        if not user_input:
            continue

        if user_input in ("/quit", "/exit"):
            console.print("  [dim]Goodbye![/dim]")
            break

        try:
            if user_input == "/help":
                _print_help(console)
            elif user_input == "/config":
                _print_config(console)
            elif user_input.startswith("/config set "):
                _handle_config_set(console, user_input[12:])
                # Rebuild MemoryBase if tenant or agent changed
                new_tid = os.environ.get("PESTO_TENANT_ID", "default")
                new_aid = os.environ.get("PESTO_AGENT_ID", "default")
                if new_tid != tenant_id or new_aid != base.long_term_memory.agent_id:
                    tenant_id = new_tid
                    await base.aclose()
                    base = MemoryBase(
                        embedder=base.embedder,
                        store=store,
                        tenant_id=tenant_id,
                        agent_id=new_aid,
                    )
                    console.print(
                        f"  [green]Switched to[/green]"
                        f" tenant=[bold]{tenant_id}[/bold]"
                        f"  agent=[bold]{new_aid}[/bold]"
                    )
            elif user_input.startswith("/tenant"):
                name = user_input[7:].strip()
                if not name:
                    console.print(f"  Current tenant: [bold]{tenant_id}[/bold]")
                    console.print("  [yellow]Usage:[/yellow] /tenant <name>")
                else:
                    set_credential("PESTO_TENANT_ID", name)
                    tenant_id = name
                    await base.aclose()
                    base = MemoryBase(
                        embedder=base.embedder,
                        store=store,
                        tenant_id=tenant_id,
                        agent_id=base.long_term_memory.agent_id,
                    )
                    console.print(
                        f"  [green]Switched to tenant [bold]{tenant_id}[/bold][/green]"
                    )
            elif user_input.startswith("/agent"):
                name = user_input[6:].strip()
                if not name:
                    console.print(
                        f"  Current agent:"
                        f" [bold]{base.long_term_memory.agent_id}"
                        f"[/bold]"
                    )
                    console.print("  [yellow]Usage:[/yellow] /agent <name>")
                else:
                    set_credential("PESTO_AGENT_ID", name)
                    await base.aclose()
                    base = MemoryBase(
                        embedder=base.embedder,
                        store=store,
                        tenant_id=tenant_id,
                        agent_id=name,
                    )
                    console.print(
                        f"  [green]Switched to agent [bold]{name}[/bold][/green]"
                    )
            elif user_input.startswith("/config "):
                console.print(
                    "  [yellow]Usage:[/yellow] /config or /config set <KEY> <VALUE>"
                )
            elif user_input == "/memories rf":
                await _handle_memories(store, tenant_id, console, show_rf=True)
            elif user_input == "/memories":
                await _handle_memories(store, tenant_id, console)
            elif user_input == "/clear":
                await _handle_clear(store, tenant_id, console)
            elif user_input.startswith("/add "):
                await _handle_add(base, console, user_input[5:].strip())
            elif user_input.startswith("/"):
                console.print(
                    f"  [yellow]Unknown command:[/yellow] {user_input.split()[0]}"
                )
                console.print("  Type [green]/help[/green] for available commands.")
            else:
                await _handle_search(base, console, user_input)
        except Exception as e:
            exc_name = type(e).__name__
            msg = str(e)
            if "GEMINI" in msg.upper() or "api_key" in msg.lower():
                console.print(
                    "  [red]Error:[/red] GEMINI_API_KEY is required"
                    " for this operation.\n"
                    "  Set it with: [green]/config set"
                    " GEMINI_API_KEY <your-key>[/green]"
                )
            else:
                console.print(f"  [red]Error:[/red] {exc_name}: {msg}")

    # Drain the live base's write pipeline before the caller closes the store.
    await base.aclose()


def _print_startup_status(console: Console, tenant_id: str, agent_id: str) -> None:
    """Show which credentials are active after connecting."""
    status = get_credential_status()
    db_set = any(s for k, s, _ in status if k == "DATABASE_URL" and s)
    api_set = any(s for k, s, _ in status if k == "GEMINI_API_KEY" and s)

    parts: list[Text | str] = []
    if db_set:
        parts.append("[green]database[/green] connected")
    if api_set:
        parts.append("[green]LLM[/green] ready")
    else:
        parts.append(
            "[yellow]LLM[/yellow] not configured"
            " [dim](set GEMINI_API_KEY for /add)[/dim]"
        )
    parts.append(f"[dim]tenant=[/dim]{tenant_id}  [dim]agent=[/dim]{agent_id}")

    console.print("  " + "  |  ".join(parts))


async def _startup_and_repl() -> None:
    import logging
    import os

    console = Console()
    logger.disable("pesto_core")
    logging.getLogger("sentence_transformers").setLevel(logging.WARNING)
    os.environ.setdefault("SAFETENSORS_FAST_GPU", "1")
    os.environ.setdefault("TQDM_DISABLE", "1")

    load_credentials()

    console.print(_BANNER)
    console.print("  Connecting to database...", end=" ")
    base, store, tenant_id, agent_id = await build_memory_base()
    console.print("[green]done.[/green]")
    _print_startup_status(console, tenant_id, agent_id)
    console.print()
    console.print("  Type [green]/help[/green] for commands, or just type to search.")
    console.print()
    try:
        await _repl(base, store, tenant_id, console)
    finally:
        await store.close()


def main() -> None:
    """Sync entry point for the CLI."""
    console = Console()
    try:
        asyncio.run(_startup_and_repl())
    except ValueError as e:
        msg = str(e)
        if "DATABASE_URL" in msg or "connection_string" in msg:
            console.print()
            console.print("  [red]Error:[/red] DATABASE_URL must be set.")
            console.print()
            console.print("  Set it with one of:")
            console.print(
                "    [green]export DATABASE_URL[/green]=postgresql://user:pass@localhost:5432/pesto"
            )
            console.print(
                "    [green]/config set DATABASE_URL[/green] postgresql://user:pass@localhost:5432/pesto"
            )
            console.print("    Add to [dim].env[/dim] file in the project root")
            console.print()
        elif "GEMINI" in msg.upper() or "api_key" in msg.lower():
            console.print("  [red]Error:[/red] GEMINI_API_KEY must be set.")
        else:
            console.print(f"  [red]Error:[/red] {e}")
    except KeyboardInterrupt:
        pass
    except Exception as e:
        exc_name = type(e).__name__
        if "OperationalError" in exc_name or "connection" in str(e).lower():
            console.print()
            console.print(
                "  [red]Error:[/red] Could not connect to the database."
                " Is Postgres running?"
            )
            console.print("  Start it with: [green]docker compose up -d[/green]")
            console.print()
        else:
            console.print(f"  [red]Error:[/red] {exc_name}: {e}")
