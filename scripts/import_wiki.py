"""Validate or import an Open Knowledge Format v0.3 bundle.

The bundle is a directory of Markdown files. This script does not follow
the deprecated GoogleCloudPlatform repository. The pinned text is OKF v0.3,
commit 527e81aff55992be21507e97004286789126f88c.

Examples:

    python scripts/import_wiki.py validate ~/wiki
    python scripts/import_wiki.py validate ~/wiki --lenient
    PESTO_API_KEY=... python scripts/import_wiki.py import ~/wiki \\
        --namespace <uuid> --dry-run
    python scripts/import_wiki.py import ~/wiki --local \\
        --tenant local --namespace <uuid> --agent wiki --lenient

``validate`` does not open the database and does not need a key. ``import``
reads DATABASE_URL or PESTO_DATABASE_URL. It uses the same identity rules as
stdio: ``PESTO_API_KEY`` (or ``--api-key``) is looked up like HTTP
``X-API-Key``. The tenant is the key's tenant. A bound key can act only as
that agent. ``--local`` or ``PESTO_IMPORT_AUTH=local`` is the explicit
unauthenticated path, the same trust as ``PESTO_STDIO_AUTH=local``, and
requires ``--tenant`` and ``--agent``. Do not combine it with a key.

``--lenient`` accepts Obsidian wikilinks, a list of source path strings, and
log headings of the form ``## [YYYY-MM-DD] action | title``. A slug collision
still refuses the import. Nothing is deleted.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from pesto_core.wiki.importer import (  # noqa: E402
    ImportRefusedError,
    blocking_errors,
    import_bundle,
)
from pesto_core.wiki.okf import load_bundle  # noqa: E402
from pesto_core.wiki.report import bundle_report as _report  # noqa: E402


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    validate = sub.add_parser("validate", help="Check a bundle against OKF v0.3")
    validate.add_argument("wiki", type=Path)
    validate.add_argument(
        "--lenient",
        action="store_true",
        help="Also accept wikilinks, string sources, and bracketed log dates",
    )

    import_cmd = sub.add_parser("import", help="Load a bundle into a namespace")
    import_cmd.add_argument("wiki", type=Path)
    import_cmd.add_argument("--namespace", required=True)
    import_cmd.add_argument("--tenant", default=None)
    import_cmd.add_argument("--agent", default=None)
    import_cmd.add_argument(
        "--api-key",
        default=None,
        help="API key. Defaults to PESTO_API_KEY. Not stored.",
    )
    import_cmd.add_argument(
        "--local",
        action="store_true",
        help="Unauthenticated import. Requires --tenant and --agent. "
        "Same trust as PESTO_STDIO_AUTH=local.",
    )
    import_cmd.add_argument("--lenient", action="store_true")
    import_cmd.add_argument(
        "--dry-run",
        action="store_true",
        help="Report create, update, and skip without writing",
    )
    return parser


def _credentials(args: argparse.Namespace) -> tuple[str | None, str | None, bool]:
    """Return ``(api_key, error, local)`` before the database is opened."""
    local = args.local or os.environ.get("PESTO_IMPORT_AUTH") == "local"
    other = os.environ.get("PESTO_IMPORT_AUTH")
    if other not in (None, "", "local"):
        return None, "PESTO_IMPORT_AUTH must be 'local' or unset", False
    api_key = args.api_key or os.environ.get("PESTO_API_KEY") or None
    if local and api_key:
        return None, "do not combine --local with an API key", False
    if not local and not api_key:
        return (
            None,
            "import requires PESTO_API_KEY or --api-key, "
            "or --local / PESTO_IMPORT_AUTH=local",
            False,
        )
    if local and (not args.tenant or not args.agent):
        return None, "--local requires --tenant and --agent", False
    return api_key, None, local


async def _identity(
    store, args: argparse.Namespace, api_key: str | None
) -> tuple[str, str]:
    """Tenant and agent for a key, using the same binding rules as HTTP."""
    from pesto_server.auth import (
        AgentBindingError,
        lookup_api_key_record,
        resolve_agent_id,
    )

    record = await lookup_api_key_record(store, api_key or "")
    if record is None:
        raise ValueError("invalid API key")
    if args.tenant and args.tenant != record.tenant_id:
        raise ValueError("--tenant does not match the API key's tenant")
    try:
        agent_id = resolve_agent_id(args.agent, record.agent_id)
    except AgentBindingError as exc:
        raise ValueError(str(exc)) from exc
    return record.tenant_id, agent_id


async def _import(args: argparse.Namespace) -> int:
    from pesto_core.long_term.postgres_store import PostgresMemoryStore

    api_key, error, local = _credentials(args)
    if error:
        print(error, file=sys.stderr)
        return 2
    bundle = load_bundle(args.wiki, lenient=args.lenient)
    store = PostgresMemoryStore()
    try:
        await store.setup()
        if local:
            tenant_id, agent_id = args.tenant, args.agent
        else:
            tenant_id, agent_id = await _identity(store, args, api_key)
        report = await import_bundle(
            store,
            bundle,
            tenant_id=tenant_id,
            namespace_id=args.namespace,
            agent_id=agent_id,
            dry_run=args.dry_run,
        )
    except ImportRefusedError as exc:
        print(json.dumps(_report(exc.bundle), indent=2))
        return 1
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    finally:
        await store.close()
    print(json.dumps(report, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "validate":
        bundle = load_bundle(args.wiki, lenient=args.lenient)
        print(json.dumps(_report(bundle), indent=2))
        blocked = blocking_errors(bundle)
        return 1 if blocked else 0
    return asyncio.run(_import(args))


if __name__ == "__main__":
    raise SystemExit(main())
