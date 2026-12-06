import argparse
import fcntl
import json
import re
import subprocess
import sys
from pathlib import Path

from backup_restore import PRIVATE, SOURCE, backup, restore, sql, wait_velero
from prepare_program import ROOT, load_json, save_json


def check(namespace, run, reference, expected_code):
    command = [sys.executable, "-u", str(Path(__file__).with_name("verify_program.py")),
               namespace, run, str(reference)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=100)
    print(result.stdout, end="")
    if result.returncode != expected_code:
        raise RuntimeError(result.stderr.strip() or f"unexpected exit code: {result.returncode}")
    return {"reference": reference.name, "exit_code": result.returncode,
            "output": result.stdout.splitlines()}


def experiment(run):
    private = PRIVATE / run
    refs = ROOT / "evidence/programs" / run
    backups = ROOT / "evidence/backups" / run
    first = load_json(refs / "program_v1.json")
    latest = load_json(refs / "program_v2.json")
    early = load_json(backups / "backup_v1.json")
    event = int(early["event_id"])
    if (len(first) != 2 or len(latest) != 3 or any(row not in latest for row in first)
            or any(row["event_id"] != event for row in latest)):
        raise ValueError("invalid references")

    with (PRIVATE / "archive.lock").open("a") as lock, (private / "run.lock").open("a") as run_lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        fcntl.flock(run_lock, fcntl.LOCK_EX)
        wait_velero("backups.velero.io", early["name"], SOURCE)
        current = sql(SOURCE, f"SELECT json_agg(json_build_array(id,title) ORDER BY id) FROM talks WHERE event_id={event}")
        if json.loads(current) != sorted([row["id"], row["title"]] for row in latest):
            raise ValueError("source differs from v2")

        partial = backup(run, 2, latest, backups, exclude_talks=True)

    empty_ns = restore(run + "-empty", partial, refs / "program_v2.json", private, backups, allow_mismatch=True)
    empty_count = int(sql(empty_ns, "SELECT count(*) FROM public.talks"))
    event_count = int(sql(empty_ns, f"SELECT count(*) FROM public.events WHERE id={event}"))
    if empty_count != 0 or event_count != 1:
        raise ValueError("unexpected partial restore")

    empty_check = check(empty_ns, run, refs / "program_v2.json", 1)
    early_ns = restore(run + "-early", early, refs / "program_v1.json", private, backups)
    early_checks = [check(early_ns, run, refs / "program_v1.json", 0),
                    check(early_ns, run, refs / "program_v2.json", 1)]

    report = {"event_id": event,
              "partial": {"backup": partial["name"], "namespace": empty_ns, "talks_in_db": empty_count,
                          "conference_in_db": event_count, "checks": [empty_check]},
              "early": {"backup": early["name"], "namespace": early_ns, "checks": early_checks}}
    path = backups / f"checks-{empty_ns}.json"
    save_json(path, report)
    print(path.relative_to(ROOT))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="check partial and early Velero backups")
    parser.add_argument("run", help="existing backup run")
    run = parser.parse_args().run
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?", run):
        parser.error("invalid run name")
    try:
        experiment(run)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error))
