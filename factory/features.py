"""The feature list: the factory's shared memory of what done means.

Rules (from Anthropic's long-running agent harness work):
- Every feature starts with "passes": false.
- JSON, not Markdown: models are less likely to rewrite it.
- Only the gate flips a feature to passing. Builders never edit this file.

feature_list.json holds the plan and the pass marks. It changes on the base
branch only when a plan is written, a feature is added, or a passing branch is
merged. The run bookkeeping (tries, the last failure) lives in
factory_state.json, so a review branch never conflicts with the base branch.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

FILE = "feature_list.json"
STATE_FILE = "factory_state.json"


class FeatureListError(ValueError):
    """feature_list.json cannot be used as written."""


@dataclass
class Feature:
    id: str
    description: str
    steps: list[str] = field(default_factory=list)
    category: str = "functional"
    passes: bool = False
    tries: int = 0          # kept in factory_state.json
    last_reason: str = ""   # kept in factory_state.json

    @classmethod
    def from_dict(cls, d: dict) -> "Feature":
        if not isinstance(d, dict) or "id" not in d or "description" not in d:
            raise FeatureListError(f'every feature needs an "id" and a "description": {str(d)[:120]}')
        return cls(
            id=str(d["id"]),
            description=str(d["description"]),
            steps=[str(s) for s in d.get("steps", [])],
            category=str(d.get("category", "functional")),
            passes=bool(d.get("passes", False)),
            tries=int(d.get("tries", 0)),
            last_reason=str(d.get("last_reason", "")),
        )

    def spec(self) -> dict:
        # "passes" sits between two lines that do not change. So the gate's flip on a review branch
        # never touches the same lines as a feature that someone adds on the base branch meanwhile.
        return {"id": self.id, "category": self.category, "passes": self.passes,
                "description": self.description, "steps": self.steps}


def parse(text: str) -> list[Feature]:
    """The features in the text of a feature_list.json, with no tries."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise FeatureListError(f"{FILE} is not valid JSON: {e}") from e
    items = data.get("features") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise FeatureListError(f'{FILE} must hold {{"features": [...]}}')
    feats = [Feature.from_dict(x) for x in items]
    ids = [f.id for f in feats]
    if len(ids) != len(set(ids)):
        raise FeatureListError(f"{FILE} has duplicate ids")
    return feats


def load(repo: Path, state: dict[str, dict] | None = None) -> list[Feature]:
    """Read feature_list.json, with tries and the last failure from factory_state.json.

    `state` is the bookkeeping when it does not live next to the feature list
    (state = "branch"). Left out, it is read from factory_state.json in `repo`.
    """
    path = Path(repo) / FILE
    if not path.exists():
        return []
    feats = parse(path.read_text())
    state = load_state(repo) if state is None else state
    for f in feats:
        if f.id in state:
            f.tries = int(state[f.id].get("tries", f.tries))
            f.last_reason = str(state[f.id].get("last_reason", f.last_reason))
    return feats


def save(repo: Path, feats: list[Feature]) -> None:
    """Write the plan and the pass marks. Tries and reasons go to factory_state.json (save_state)."""
    payload = {"features": [f.spec() for f in feats]}
    (Path(repo) / FILE).write_text(json.dumps(payload, indent=2) + "\n")


def parse_state(text: str | None) -> dict[str, dict]:
    """The bookkeeping in the text of a factory_state.json. Text that cannot be read gives an empty one."""
    try:
        data = json.loads(text or "")
    except json.JSONDecodeError:
        return {}
    feats = data.get("features", {}) if isinstance(data, dict) else {}
    return feats if isinstance(feats, dict) else {}


def load_state(repo: Path) -> dict[str, dict]:
    path = Path(repo) / STATE_FILE
    return parse_state(path.read_text()) if path.exists() else {}


def save_state(repo: Path, feats: list[Feature], results: dict[str, str] | None = None) -> None:
    """Write tries and the last failure for each feature. results maps id to "pass" or "fail" for this run."""
    old = load_state(repo)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    state = {}
    for f in feats:
        entry = dict(old.get(f.id, {}))
        entry["tries"], entry["last_reason"] = f.tries, f.last_reason
        if results and f.id in results:
            entry["last_result"], entry["updated"] = results[f.id], stamp
        if entry["tries"] or entry.get("last_result"):
            state[f.id] = entry
    (Path(repo) / STATE_FILE).write_text(json.dumps({"features": state}, indent=2) + "\n")


def next_failing(feats: list[Feature], limit: int, max_tries: int) -> list[Feature]:
    """Pick the next features to build: failing, and not out of tries."""
    return [f for f in feats if not f.passes and f.tries < max_tries][:limit]


def next_id(feats: list[Feature]) -> str:
    """The next free id in the F001 style."""
    numbers = [int(f.id[1:]) for f in feats if f.id[:1] == "F" and f.id[1:].isdigit()]
    return f"F{(max(numbers) if numbers else 0) + 1:03d}"


def check_no_tampering(before: list[Feature], after: list[Feature]) -> list[str]:
    """Return problems if anyone removed, rewrote, added or self-passed a feature."""
    problems: list[str] = []
    b = {f.id: f for f in before}
    a = {f.id: f for f in after}
    for fid in b:
        if fid not in a:
            problems.append(f"feature {fid} was removed")
            continue
        if (a[fid].description, a[fid].steps) != (b[fid].description, b[fid].steps):
            problems.append(f"feature {fid} was rewritten")
        if a[fid].passes and not b[fid].passes:
            problems.append(f"feature {fid} was marked passing outside the gate")
    for fid in a:
        if fid not in b:
            problems.append(f"feature {fid} was added")
    return problems
