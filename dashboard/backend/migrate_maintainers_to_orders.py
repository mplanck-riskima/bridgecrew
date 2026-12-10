#!/usr/bin/env python3
"""
One-off migration: turn every project maintainer into a recurring order.

For each document in `project_maintainers` this creates one order in `scheduled_tasks`
(prompt built from the maintainer's three text fields, posting to the project's Discord
thread) and then disables the maintainer so it cannot also fire. Maintainer documents are
otherwise left untouched; the collection is never dropped.

A maintainer is skipped (and reported) when its project is missing or has no
`discord_channel_id`: an order with no channel would post to the main channel instead.

Safe to run more than once: a maintainer that already has an order
(`migrated_from_maintainer`) is not migrated again, only made sure to be disabled.

Usage (from dashboard/backend):
    MONGODB_URI=<uri> python migrate_maintainers_to_orders.py --dry-run
    MONGODB_URI=<uri> MONGODB_DATABASE=<name> python migrate_maintainers_to_orders.py

Restart the dashboard backend afterwards so the scheduler picks up the new orders.
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass

from pymongo import MongoClient

DEFAULT_DATABASE = "bridgecrew_dev"  # same default as app/config.py


@dataclass
class Result:
    maintainer_id: str
    name: str
    action: str  # "created" | "already-migrated" | "skipped"
    detail: str = ""


def build_prompt(project_name: str, maintainer: dict) -> str:
    """The prompt a maintainer run posts today, without its trailing scheduling marker."""
    return (
        f"You are the automated maintainer for project {project_name}.\n\n"
        f"Log sources to check:\n{maintainer.get('log_sources', '')}\n\n"
        f"How to detect if something went wrong:\n{maintainer.get('detection_instructions', '')}\n\n"
        f"How to fix issues when found:\n{maintainer.get('fix_instructions', '')}\n\n"
        f"Review the logs, apply the detection criteria, fix any issues found, "
        f"and report your findings."
    )


def migrate(db, dry_run: bool = False) -> list[Result]:
    maintainers = db["project_maintainers"]
    orders = db["scheduled_tasks"]
    projects = db["projects"]
    results: list[Result] = []

    for m in list(maintainers.find()):
        mid = str(m["_id"])
        name = m.get("name", mid)

        existing = orders.find_one({"migrated_from_maintainer": mid})
        if existing is not None:
            if m.get("enabled") and not dry_run:
                maintainers.update_one({"_id": m["_id"]}, {"$set": {"enabled": False}})
            results.append(Result(mid, name, "already-migrated"))
            continue

        project = projects.find_one({"project_id": m.get("project_id", "")})
        if project is None:
            results.append(Result(mid, name, "skipped", f"project {m.get('project_id')!r} not found"))
            continue
        channel = project.get("discord_channel_id") or ""
        if not channel:
            results.append(Result(mid, name, "skipped", "project has no discord_channel_id"))
            continue

        if not dry_run:
            order = {
                "name": name,
                "project_id": m["project_id"],
                "prompt": build_prompt(project.get("name", m["project_id"]), m),
                "prompt_template_id": "",
                "discord_channel_id": channel,
                "cron_expr": m.get("cron_expr", ""),
                "run_at": None,
                "completed_at": None,
                "enabled": bool(m.get("enabled", True)),
                "feature_name": "",
                "last_run": m.get("last_run"),
                "last_status": m.get("last_status", "unknown"),
                "migrated_from_maintainer": mid,
            }
            order_id = orders.insert_one(order).inserted_id
            # Insert first, disable second: a crash in between is repaired by re-running.
            maintainers.update_one(
                {"_id": m["_id"]},
                {"$set": {"enabled": False, "migrated_to_order": str(order_id)}},
            )
        results.append(Result(mid, name, "created"))

    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Turn project maintainers into recurring orders.")
    parser.add_argument("--dry-run", action="store_true", help="show what would happen, write nothing")
    args = parser.parse_args(argv)

    uri = os.environ.get("MONGODB_URI")
    if not uri:
        print("MONGODB_URI is not set", file=sys.stderr)
        return 2
    db = MongoClient(uri)[os.environ.get("MONGODB_DATABASE", DEFAULT_DATABASE)]

    results = migrate(db, dry_run=args.dry_run)
    prefix = "[dry run] " if args.dry_run else ""
    for r in results:
        print(f"{prefix}{r.action:<16} {r.name} ({r.maintainer_id}){': ' + r.detail if r.detail else ''}")
    counts = {a: sum(1 for r in results if r.action == a) for a in ("created", "already-migrated", "skipped")}
    print(f"{prefix}{len(results)} maintainer(s): {counts['created']} created, "
          f"{counts['already-migrated']} already migrated, {counts['skipped']} skipped")
    if counts["skipped"]:
        print("Skipped maintainers are still enabled and unchanged: fix their project's channel and re-run.")
    if counts["created"]:
        print("NOTE: the bot ignores maintainer posts today (they end in [scheduled-order], not [order]), "
              "so maintainers may not have been doing anything. The new orders WILL run on their schedule "
              "once the backend reloads: pause any you are not ready for.")
    if not args.dry_run and counts["created"]:
        print("Restart the dashboard backend so the scheduler loads the new orders.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
