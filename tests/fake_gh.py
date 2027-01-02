"""A stand-in for the GitHub CLI, for the test that runs the last step of action.yml as it is written.

It knows the two calls that step makes:

    gh pr list --head BRANCH --state open --json number --jq length
    gh pr create --head BRANCH --base BASE --title TITLE --body-file FILE

The pull requests are kept in the JSON file that FAKE_GH_FILE names, so a test can read what was opened.
"""
import json
import os
import sys
from pathlib import Path


def option(args: list[str], name: str) -> str:
    return args[args.index(name) + 1] if name in args else ""


def main(args: list[str]) -> int:
    store = Path(os.environ["FAKE_GH_FILE"])
    pulls = json.loads(store.read_text()) if store.exists() else []
    if args[:2] == ["pr", "list"]:
        print(sum(p["head"] == option(args, "--head") and p["state"] == "open" for p in pulls))
        return 0
    if args[:2] == ["pr", "create"]:
        pulls.append({"head": option(args, "--head"), "base": option(args, "--base"), "title": option(args, "--title"),
                      "body": Path(option(args, "--body-file")).read_text(), "state": "open"})
        store.write_text(json.dumps(pulls, indent=2))
        return 0
    print(f"fake gh: unknown call {args}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
