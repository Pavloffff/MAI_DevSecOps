import argparse
import sys
from contextlib import ExitStack
from pathlib import Path
from subprocess import SubprocessError

from check_kubernetes import forward_api, request
from prepare_program import load_json, login


def index_talks(rows, event_id):
    if not isinstance(rows, list):
        raise ValueError("expected a list of talks")

    titles = {}
    for row in rows:
        if not isinstance(row, dict) or type(row.get("id")) is not int or not isinstance(row.get("title"), str):
            raise ValueError("invalid talk")
        if row.get("event_id") != event_id:
            raise ValueError("wrong conference")
        if row["id"] in titles:
            raise ValueError(f"duplicate talk ID {row['id']}")
        titles[row["id"]] = row["title"]

    return titles


def show_changes(expected, actual):
    if expected == actual:
        print(f"program matches, talks: {len(actual)}")
        return 0

    for talk_id in sorted(expected.keys() - actual.keys()):
        print(f"missing talk {talk_id}: {expected[talk_id]}")
    for talk_id in sorted(actual.keys() - expected.keys()):
        print(f"extra talk {talk_id}: {actual[talk_id]}")
    for talk_id in sorted(expected.keys() & actual.keys()):
        if expected[talk_id] != actual[talk_id]:
            print(f"renamed talk {talk_id}: {expected[talk_id]} -> {actual[talk_id]}")
    return 1


def verify(namespace, run, reference):
    step = "account"
    try:
        if Path(run).name != run or run in ("", ".."):
            raise ValueError("invalid run name")
        state = load_json(Path.home() / ".local/state/mai-devsecops/programs" / run / "state.json")
        event_id = state["event_id"]
        if type(event_id) is not int or not isinstance(state["account"], dict):
            raise ValueError("invalid run state")

        step = "reference"
        expected = index_talks(load_json(reference), event_id)

        with ExitStack() as stack:
            step = "port-forward"
            base = stack.enter_context(forward_api(namespace))

            step = "login"
            token = login(base, state, allow_registration=False)

            step = "get-program"
            rows = request(base, f"/events/{event_id}/talks", token=token)
            # lab5 возвращает null, когда у конференции нет докладов.
            actual = index_talks([] if rows is None else rows, event_id)

        return show_changes(expected, actual)
    except (OSError, ValueError, RuntimeError, SubprocessError, KeyError, TypeError) as error:
        print(f"error [{step}]: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="compare a restored conference program by ID and title")
    parser.add_argument("namespace", help="restored Kubernetes namespace")
    parser.add_argument("run", help="run containing the participant account")
    parser.add_argument("reference", type=Path, help="saved program JSON")
    args = parser.parse_args()
    sys.exit(verify(args.namespace, args.run, args.reference))
