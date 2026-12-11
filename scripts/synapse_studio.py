"""Synapse Studio CLI: serve the web interface and manage team accounts.

    python scripts/synapse_studio.py serve [--host 127.0.0.1] [--port 8765] [--tls-cert C --tls-key K]
    python scripts/synapse_studio.py user add --username maicon --name "Maicon Adone" --role admin
    python scripts/synapse_studio.py user list
    python scripts/synapse_studio.py user disable|enable --username <u>
    python scripts/synapse_studio.py audit [--last 50]

Passwords are typed by the person at the prompt (never as an argument) and
stored only as salted hashes in config/studio_users.json, which stays out of Git.
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.studio.app import load_policy  # noqa: E402
from scripts.synapse_lib.studio.auth import AuthError, UserStore  # noqa: E402
from scripts.synapse_lib.studio.jobs import JobRunner  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    policy = load_policy(ROOT)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--host", default=policy["server"]["default_host"])
    serve.add_argument("--port", type=int, default=policy["server"]["default_port"])
    serve.add_argument("--tls-cert")
    serve.add_argument("--tls-key")
    user = sub.add_parser("user")
    user_sub = user.add_subparsers(dest="user_command", required=True)
    add = user_sub.add_parser("add")
    add.add_argument("--username", required=True)
    add.add_argument("--name", required=True, help="display name; it signs approvals (prod: must match config/cicd_policy.json)")
    add.add_argument("--role", required=True, choices=sorted(policy["roles"]))
    user_sub.add_parser("list")
    for name in ("disable", "enable"):
        toggle = user_sub.add_parser(name)
        toggle.add_argument("--username", required=True)
    audit = sub.add_parser("audit")
    audit.add_argument("--last", type=int, default=50)
    args = parser.parse_args(argv)

    store = UserStore(ROOT / policy["users"]["file"], policy)
    try:
        if args.command == "serve":
            from scripts.synapse_lib.studio.server import serve as run  # noqa: PLC0415

            run(ROOT, args.host, args.port, args.tls_cert, args.tls_key)
            return 0
        if args.command == "audit":
            print(json.dumps(JobRunner(ROOT, policy).audit_tail(args.last), ensure_ascii=False, indent=2))
            return 0
        if args.user_command == "add":
            password = getpass.getpass("Senha (minimo %s caracteres): " % policy["users"]["password_min_length"])
            if password != getpass.getpass("Repita a senha: "):
                print("As senhas nao conferem.", file=sys.stderr)
                return 2
            print(json.dumps({"ok": True, "user": store.add(args.username, args.name, args.role, password)}, ensure_ascii=False))
            return 0
        if args.user_command == "list":
            print(json.dumps(store.list(), ensure_ascii=False, indent=2))
            return 0
        store.set_disabled(args.username, args.user_command == "disable")
        print(json.dumps({"ok": True, "username": args.username, "disabled": args.user_command == "disable"}))
        return 0
    except (AuthError, ValueError) as error:
        print(f"Erro: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
