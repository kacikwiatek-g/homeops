"""Interactive CLI runner and HITL approval manager for HomeOps (`python -m homeops.cli`)."""

from __future__ import annotations

import argparse
import asyncio
import json
import uuid
from collections.abc import Sequence

from google.adk.runners import Runner
from google.genai import types as genai_types
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from homeops.agent import build_homeops_app
from homeops.config import get_settings
from homeops.guardrails.hitl import approve_pending_action, reject_pending_action
from homeops.storage.db import get_db
from homeops.storage.seed import ensure_seeded, seed_all
from homeops.storage.sessions import build_session_service
from homeops.tools.registry import execute_tool_by_name

console = Console()


def _render_routing_table() -> None:
    routing = get_settings().model_routing_map()
    table = Table(title="HomeOps Strategic Model Routing")
    table.add_column("Agent / Component", style="cyan")
    table.add_column("Tier", style="magenta")
    table.add_column("Model ID", style="green")
    table.add_column("Rationale")
    for name, meta in routing.items():
        table.add_row(name, meta["tier"], meta["model"], meta["rationale"])
    console.print(table)


def _render_pending_approvals() -> None:
    approvals = get_db().list_pending_approvals(status="pending")
    if not approvals:
        console.print("[dim]No pending HITL approvals.[/dim]")
        return
    table = Table(title="Pending HITL Approvals")
    table.add_column("Approval ID", style="bold yellow")
    table.add_column("Tool", style="cyan")
    table.add_column("Est. Cost ($)", justify="right")
    table.add_column("Reason")
    table.add_column("Redacted Args")
    for item in approvals:
        cost = (
            f"{item['estimated_cost_usd']:.2f}" if item["estimated_cost_usd"] is not None else "-"
        )
        table.add_row(
            item["approval_id"],
            item["tool_name"],
            cost,
            item["reason"],
            json.dumps(item["redacted_args"]),
        )
    console.print(table)


def _render_memories() -> None:
    memories = get_db().list_memories()
    if not memories:
        console.print("[dim]No consolidated homeowner memories stored yet.[/dim]")
        return
    table = Table(title="Consolidated Homeowner Memories (PII-Redacted)")
    table.add_column("Category", style="cyan")
    table.add_column("Key", style="green")
    table.add_column("Value")
    table.add_column("Updated")
    for mem in memories:
        table.add_row(mem["category"], mem["fact_key"], mem["fact_value"], mem["updated_at"])
    console.print(table)


async def _run_interactive_chat(user_id: str, session_id: str) -> None:
    settings = get_settings()
    adk_app, plugin = build_homeops_app(settings, init_telemetry=True)
    session_service = build_session_service(settings)
    runner = Runner(app=adk_app, session_service=session_service)

    existing = await session_service.get_session(
        app_name=adk_app.name,
        user_id=user_id,
        session_id=session_id,
    )
    if existing is None:
        await session_service.create_session(
            app_name=adk_app.name,
            user_id=user_id,
            session_id=session_id,
        )

    console.print(
        Panel.fit(
            f"[bold]HomeOps Concierge CLI[/bold] (session=[cyan]{session_id}[/cyan])\n"
            "Commands: /approvals, /approve <id>, /reject <id>, /memories, /routing, /exit",
            border_style="blue",
        )
    )

    try:
        while True:
            try:
                user_input = console.input("[bold green]You>[/bold green] ").strip()
            except (EOFError, KeyboardInterrupt):
                break

            if not user_input:
                continue
            if user_input in {"/exit", "/quit"}:
                break
            if user_input == "/approvals":
                _render_pending_approvals()
                continue
            if user_input == "/memories":
                _render_memories()
                continue
            if user_input == "/routing":
                _render_routing_table()
                continue
            if user_input.startswith("/approve "):
                approval_id = user_input.split(maxsplit=1)[1].strip()
                res = approve_pending_action(approval_id, executor=execute_tool_by_name)
                console.print_json(data=res)
                continue
            if user_input.startswith("/reject "):
                parts = user_input.split(maxsplit=2)
                approval_id = parts[1].strip()
                notes = parts[2].strip() if len(parts) > 2 else "Rejected via CLI."
                res = reject_pending_action(approval_id, decision_notes=notes)
                console.print_json(data=res)
                continue

            message = genai_types.Content(
                role="user",
                parts=[genai_types.Part.from_text(text=user_input)],
            )
            final_chunks: list[str] = []
            async for event in runner.run_async(
                user_id=user_id,
                session_id=session_id,
                new_message=message,
            ):
                content = getattr(event, "content", None)
                if content and getattr(content, "parts", None):
                    for part in content.parts:
                        if getattr(part, "text", None):
                            final_chunks.append(part.text)
            reply = "\n".join(final_chunks).strip() or "[No text response returned]"
            console.print(Panel(reply, title="HomeOps", border_style="cyan"))
    finally:
        await plugin.memory_consolidator.flush()
        console.print("[dim]Flushed background memory tasks. Goodbye.[/dim]")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="homeops",
        description="HomeOps — Home Maintenance, Warranty & Contractor Concierge CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    seed_cmd = sub.add_parser("seed", help="Seed SQLite database and manual vector store")
    seed_cmd.add_argument("--force", action="store_true", help="Re-seed and re-index all fixtures")

    sub.add_parser("status", help="Show seeded counts, model routing, approvals, and memories")

    approve_cmd = sub.add_parser("approve", help="Approve and execute a pending HITL action")
    approve_cmd.add_argument("approval_id", help="Pending approval ID (e.g. apr-xxxxxxxx)")
    approve_cmd.add_argument("--notes", default="Approved via CLI.", help="Audit decision notes")

    reject_cmd = sub.add_parser("reject", help="Reject a pending HITL action")
    reject_cmd.add_argument("approval_id", help="Pending approval ID (e.g. apr-xxxxxxxx)")
    reject_cmd.add_argument("--reason", default="Rejected via CLI.", help="Rejection reason")

    chat_cmd = sub.add_parser("chat", help="Launch interactive HomeOps chat session")
    chat_cmd.add_argument("--user-id", default="alex-rivera", help="Synthetic homeowner user ID")
    chat_cmd.add_argument(
        "--session-id",
        default=f"sess-{uuid.uuid4().hex[:8]}",
        help="Persistent session ID",
    )

    ui_cmd = sub.add_parser("ui", help="Launch the HomeOps interactive Web UI (FastAPI)")
    ui_cmd.add_argument("--host", default="0.0.0.0", help="Bind host (default 0.0.0.0)")
    ui_cmd.add_argument("--port", type=int, default=8080, help="Bind port (default 8080)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "seed":
        counts = seed_all(force=args.force)
        console.print_json(data={"status": "seeded", "counts": counts})
        return 0

    if args.command == "status":
        ensure_seeded()
        db = get_db()
        console.print_json(
            data={
                "appliances": len(db.list_appliances()),
                "seasonal_tasks": len(db.list_seasonal_tasks()),
                "contractors": len(db.list_contractors()),
                "parts": len(db.list_parts()),
                "pending_approvals": len(db.list_pending_approvals("pending")),
                "memories": len(db.list_memories()),
            }
        )
        _render_routing_table()
        _render_pending_approvals()
        _render_memories()
        return 0

    if args.command == "approve":
        ensure_seeded()
        res = approve_pending_action(
            args.approval_id,
            executor=execute_tool_by_name,
            decision_notes=args.notes,
        )
        console.print_json(data=res)
        return 0 if res.get("status") == "approved" else 1

    if args.command == "reject":
        ensure_seeded()
        res = reject_pending_action(args.approval_id, decision_notes=args.reason)
        console.print_json(data=res)
        return 0 if res.get("status") == "rejected" else 1

    if args.command == "chat":
        asyncio.run(_run_interactive_chat(user_id=args.user_id, session_id=args.session_id))
        return 0

    if args.command == "ui":
        import uvicorn

        ensure_seeded()
        console.print(
            Panel.fit(
                f"[bold]HomeOps Concierge Web UI[/bold] running at "
                f"[cyan]http://{args.host}:{args.port}[/cyan]",
                border_style="green",
            )
        )
        uvicorn.run("homeops.web.app:web_app", host=args.host, port=args.port)
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
