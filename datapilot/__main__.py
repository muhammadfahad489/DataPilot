"""Command line:  python -m datapilot <command>

  seed            create the sample database, monthly reports and demo users
  import-olist    load the real Olist dataset from a folder of CSV files
  create-user     add a user (or reset a password with --replace)
  ask             ask a question from the terminal
  chat            interactive chat with conversation memory
  evaluate        run the accuracy test set
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path

from .config import get_settings
from .rbac import ROLES


def _store():
    from .store import AppStore

    return AppStore(get_settings().app_db_path)


def cmd_seed(args: argparse.Namespace) -> int:
    from .seed import generate, write_monthly_reports

    settings = get_settings()
    counts = generate(settings.data_db_path, orders=args.orders, seed=args.seed)
    print(f"Sample database written to {settings.data_db_path}")
    for table, n in counts.items():
        print(f"  {table:<12} {n:>7,} rows")
    reports = write_monthly_reports(settings.data_db_path, settings.reports_dir)
    print(f"{len(reports)} monthly reports written to {settings.reports_dir}")
    if not args.no_users:
        _create_demo_users(args.demo_password)
    return 0


def _create_demo_users(password: str | None) -> None:
    store = _store()
    if not password:
        password = getpass.getpass("Password for the demo users (min 8 characters): ")
    for role in ROLES:
        store.create_user(role, password, role, replace=True)
    print(f"Demo users created: {', '.join(ROLES)} (username = role name).")


def cmd_import_olist(args: argparse.Namespace) -> int:
    from .olist_import import import_olist
    from .seed import write_monthly_reports

    settings = get_settings()
    counts = import_olist(Path(args.folder), settings.data_db_path)
    print(f"Olist data imported into {settings.data_db_path}")
    for table, n in counts.items():
        print(f"  {table:<12} {n:>7,} rows")
    write_monthly_reports(settings.data_db_path, settings.reports_dir)
    return 0


def cmd_create_user(args: argparse.Namespace) -> int:
    password = args.password or getpass.getpass("Password (min 8 characters): ")
    user = _store().create_user(args.username, password, args.role, replace=args.replace)
    print(f"User {user.username} ({user.role}) saved.")
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    from .assistant import Assistant
    from .store import User

    settings = get_settings()
    assistant = Assistant(settings, _store())
    response = assistant.ask(User(f"cli-{args.role}", args.role), args.question)
    if args.json:
        print(json.dumps(response.to_dict(), indent=2, default=str))
        return 0
    print(f"[{response.route} / {response.engine} / {response.status}]")
    print(response.answer)
    if response.sql:
        print("\nSQL:\n" + response.sql)
    if response.rows:
        print("\n" + " | ".join(response.columns))
        for row in response.rows[: args.rows]:
            print(" | ".join("" if v is None else str(v) for v in row))
        if len(response.rows) > args.rows:
            print(f"... {len(response.rows) - args.rows} more rows")
    for i, source in enumerate(response.sources, 1):
        print(f"[{i}] {source.title} - {source.section}")
    for note in response.notes:
        print(f"Note: {note}")
    return 0


def cmd_chat(args: argparse.Namespace) -> int:
    """Interactive chat with memory: follow-ups like "and in 2024?" use earlier answers."""
    from .assistant import Assistant
    from .store import User

    assistant = Assistant(get_settings(), _store())
    user = User(f"cli-{args.role}", args.role)
    conversation_id = None
    print(f"DataPilot chat as {args.role}. Empty line or Ctrl+C to quit.")
    while True:
        try:
            question = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not question:
            return 0
        response = assistant.ask(user, question, conversation_id)
        conversation_id = response.conversation_id
        print(f"[{response.route} / {response.engine}] {response.answer}")
        for note in response.notes:
            print(f"  ({note})")
        for row in response.rows[:10]:
            print("  " + " | ".join("" if v is None else str(v) for v in row))


def cmd_evaluate(args: argparse.Namespace) -> int:
    from .evaluation import run_evaluation

    report = run_evaluation(samples=args.samples, seed=args.seed, attacks=args.attacks,
                            verbose=args.verbose)
    print(report.text())
    if args.json:
        Path(args.json).write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
    return 0 if report.passed(args.min_score) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="datapilot", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("seed", help="create sample data, reports and demo users")
    p.add_argument("--orders", type=int, default=3000)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--demo-password", help="password for the demo users (asked if omitted)")
    p.add_argument("--no-users", action="store_true", help="do not create demo users")
    p.set_defaults(func=cmd_seed)

    p = sub.add_parser("import-olist", help="load the Olist Kaggle CSVs")
    p.add_argument("folder")
    p.set_defaults(func=cmd_import_olist)

    p = sub.add_parser("create-user", help="add a user")
    p.add_argument("username")
    p.add_argument("--role", choices=list(ROLES), required=True)
    p.add_argument("--password", help="asked if omitted")
    p.add_argument("--replace", action="store_true", help="overwrite an existing user")
    p.set_defaults(func=cmd_create_user)

    p = sub.add_parser("ask", help="ask a question")
    p.add_argument("question")
    p.add_argument("--role", choices=list(ROLES), default="analyst")
    p.add_argument("--rows", type=int, default=15)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ask)

    p = sub.add_parser("chat", help="interactive chat with conversation memory")
    p.add_argument("--role", choices=list(ROLES), default="analyst")
    p.set_defaults(func=cmd_chat)

    p = sub.add_parser("evaluate", help="run the generated accuracy evaluation")
    p.add_argument("--samples", type=int, default=150, help="generated data questions")
    p.add_argument("--attacks", type=int, default=40, help="generated attack prompts")
    p.add_argument("--seed", type=int, default=7, help="change it for a new question set")
    p.add_argument("--min-score", type=float, default=0.9)
    p.add_argument("--json", help="also write the full report to this file")
    p.add_argument("--verbose", action="store_true")
    p.set_defaults(func=cmd_evaluate)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, FileNotFoundError, FileExistsError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
