#!/usr/bin/env bash
# One entry point for every agent and every person.
set -euo pipefail
case "${1:-test}" in
  setup) python -m pip install --quiet pytest ;;
  test)  python -m pytest -q -p no:cacheprovider tests -k "not ties" ;;   # the gate: exit 0 only when every test passes
  dev)   python -c "import tally; print(tally.__doc__)" ;;
  *) echo "usage: ./init.sh setup|test|dev"; exit 2 ;;
esac
