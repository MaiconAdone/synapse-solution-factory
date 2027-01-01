"""Ready-to-show demonstration with invented data (config/demo_policy.json).

    python scripts/synapse_demo.py create              # test database + project + dashboard + chatbot + presentation script
    python scripts/synapse_demo.py create --base <pasta>
    python scripts/synapse_demo.py drop                # removes only the demo schemas from the test database
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.demo import Demo, DemoError  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Synapse demonstration with invented data.")
    parser.add_argument("command", choices=("create", "drop"))
    parser.add_argument("--base", type=Path, default=None, help="folder that receives the demo project (default: Documents/Projetos)")
    args = parser.parse_args()
    demo = Demo(args.base.resolve() if args.base else None, say=lambda text: print(text, file=sys.stderr, flush=True))
    try:
        result = {"removed": demo.drop()} if args.command == "drop" else demo.create()
    except DemoError as error:
        print(json.dumps({"ok": False, "error": str(error)}, indent=2, ensure_ascii=False))
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
