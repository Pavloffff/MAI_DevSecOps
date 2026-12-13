import argparse
import base64
import fcntl
import json
import re
import secrets
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from check_kubernetes import forward_api, request
from prepare_program import ROOT, load_json, login, prepare, save_json


SOURCE = "lab5"
VELERO = "velero"
KUBECTL = ["kubectl", "--kubeconfig", str(Path.home() / ".kube/mai-lab5.yaml"), "--context", "kind-mai-lab5", "--request-timeout=40s"]
ARCHIVE = "/archive/conference.dump"
PRIVATE = Path.home() / ".local/state/mai-devsecops/programs"


def kube(ns, *args, data=None):
    cmd = [*KUBECTL, "-n", ns, *args]
    result = subprocess.run(cmd, input=data, capture_output=True, text=True, timeout=220)
    
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "kubectl failed")
    
    return result.stdout.strip()


def create(ns, kind, name, **fields):
    api = "velero.io/v1" if kind in ("Backup", "Restore") else "v1"
    obj = {"apiVersion": api, "kind": kind, "metadata": {"name": name}, **fields}
    kube(ns, "create", "-f", "-", data=json.dumps(obj))


def item(ns, kind, name):
    return json.loads(kube(ns, "get", kind, name, "-o", "json"))


def helper(ns, *args):
    return kube(ns, "exec", "lab5-archive", "--", *args)


def sql(ns, query):
    return kube(
        ns, "exec", "deploy/postgres", "--", "psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "conference_db", "-c", query
    )


def wait_velero(kind, name, ns):
    deadline = time.monotonic() + 360
    while time.monotonic() < deadline:
        status = item(VELERO, kind, name).get("status", {})
        phase = status.get("phase")
        
        if phase == "Completed":
            break
        
        if phase in ("Failed", "FailedValidation", "PartiallyFailed") or status.get("errors"):
            raise RuntimeError(f"{name}: {phase}, errors={status.get('errors', 0)}")
        
        time.sleep(2)
    else:
        raise TimeoutError(name)

    action = "backup" if kind == "backups.velero.io" else "restore"
    volumes = json.loads(
        kube(VELERO, "get", f"podvolume{action}s.velero.io", "-l", f"velero.io/{action}-name={name}", "-o", "json")
    )["items"]
    
    if len(volumes) != 1:
        raise ValueError(f"{name}: expected one archive volume")
    
    volume = volumes[0]
    pod = volume["spec"]["pod"]
    if (volume["status"]["phase"] != "Completed" or pod["namespace"] != ns or 
        pod["name"] != "lab5-archive" or volume["spec"]["volume"] != "archive"):
        raise ValueError(f"{name}: archive volume mismatch")

    return {
        "phase": phase, 
        "warnings": status.get("warnings", 0),
        "volume_operation": volume["metadata"]["name"], 
        "volume_phase": "Completed"
    }


def archived_program(event_id):
    # Читаем строки talks из готового архива, чтобы проверить момент создания копии.
    dump = helper(SOURCE, "pg_restore", "--data-only", "--table=talks", "--file=-", ARCHIVE)
    rows = []
    columns = None
    for line in dump.splitlines():
        if line.startswith("COPY public.talks ("):
            columns = line.split("(", 1)[1].split(")", 1)[0].split(", ")
    
        elif line == r"\.":
            break
    
        elif columns:
            row = dict(zip(columns, line.split("\t")))
    
            if int(row["event_id"]) == event_id:
                rows.append((int(row["id"]), row["title"]))
    
    return sorted(rows)


def backup(run, version, reference, output, *, exclude_talks=False):
    suffix = "no-talks" if exclude_talks else f"v{version}"
    name = f"lab5-{run}-{suffix}"
    path = output / f"backup_{suffix}.json"
    
    kind = "backups.velero.io"
    exists = kube(VELERO, "get", kind, name, "--ignore-not-found", "-o", "name")
    event_id = reference[0]["event_id"]
    
    expected = sorted((row["id"], row["title"]) for row in reference)
    if len(expected) != version + 1 or any(row["event_id"] != event_id for row in reference):
        raise ValueError("invalid program reference")
    if exclude_talks:
        expected = []

    if exists:
        record = load_json(path)
    
        if record["event_id"] != event_id or record["talks"] != [list(row) for row in expected]:
            raise ValueError("backup belongs to another program")
    
    else:
        # После обрыва предыдущего запуска Velero еще может читать этот общий том.
        backups = json.loads(kube(VELERO, "get", kind, "-o", "json"))["items"]
        for obj in backups:
            phase = obj.get("status", {}).get("phase")
    
            if SOURCE in obj["spec"].get("includedNamespaces", []) and phase not in (
                    "Completed", "Failed", "PartiallyFailed", "FailedValidation"):
                raise RuntimeError("another backup is active")

        options = ["--exclude-table-data=public.talks"] if exclude_talks else []
        helper(SOURCE, "pg_dump", "-Fc", *options, "-f", ARCHIVE + ".tmp", "conference_db")
        helper(SOURCE, "mv", ARCHIVE + ".tmp", ARCHIVE)
    
        if archived_program(event_id) != expected:
            raise ValueError("dump differs from the reference")
    
        record = {"name": name, "event_id": event_id, "talks": expected,
                  "source_pv": item(SOURCE, "pvc", "pgdata")["spec"]["volumeName"],
                  "sha256": helper(SOURCE, "sha256sum", ARCHIVE).split()[0]}
    
        save_json(path, record)
    
        create(VELERO, "Backup", name, spec={
            "includedNamespaces": [SOURCE], "includeClusterResources": False,
            "includedResources": ["deployments.apps", "services", "secrets", "pods"],
            "labelSelector": {"matchLabels": {"lab5-backup": "include"}},
            "snapshotVolumes": False, "defaultVolumesToFsBackup": False, "ttl": "720h0m0s",
        })

    record.update(wait_velero(kind, name, SOURCE))
    save_json(path, record)
    
    print(f"backup {name}: completed, talks: {len(expected)}", flush=True)
    
    return record


def restore_service(target, record, private, output):
    create(target, "Namespace", target)

    kube(target, "create", "-f", str(ROOT / "k8s/pgdata.yaml"))
    
    # Пустой ConfigMap оставляет init-каталог PostgreSQL без schema.sql и data.sql.
    create(target, "ConfigMap", "lab5-seed")
    rules = {"version": "v1", "resourceModifierRules": [{
        "conditions": {"groupResource": "deployments.apps", "resourceNameRegex": "^api$",
                       "namespaces": [SOURCE]},
        "mergePatches": [{"patchData": json.dumps({"spec": {"replicas": 0}})}],
    }]}
    
    create(VELERO, "ConfigMap", target, data={"rules.yaml": json.dumps(rules)})
    create(VELERO, "Restore", target, spec={
        "backupName": record["name"], "includedNamespaces": [SOURCE],
        "namespaceMapping": {SOURCE: target}, "includeClusterResources": False, "restorePVs": False,
        "resourceModifier": {"kind": "ConfigMap", "name": target},
    })
    
    result = {"namespace": target, "backup": record["name"]}
    result.update(wait_velero("restores.velero.io", target, target))
    for app in ("postgres", "redis"):
        kube(target, "rollout", "status", f"deployment/{app}", "--timeout=150s")

    # У старых копий имя исходного тома есть только в кластере, если заявка еще существует.
    result["source_pv"] = record.get("source_pv")
    if not result["source_pv"]:
        result["source_pv"] = kube(SOURCE, "get", "pvc", "pgdata", "--ignore-not-found",
                                   "-o", "jsonpath={.spec.volumeName}") or None

    result["restored_pv"] = item(target, "pvc", "pgdata")["spec"]["volumeName"]
    result["tables_before_import"] = int(sql(target, "SELECT count(*) FROM pg_tables WHERE schemaname='public'"))
    result["redis_keys_before_api"] = int(kube(target, "exec", "deploy/redis", "--", "redis-cli", "DBSIZE"))
    if (result["source_pv"] == result["restored_pv"] or result["tables_before_import"]
            or result["redis_keys_before_api"] or item(target, "deploy", "api")["spec"]["replicas"] != 0):
        raise ValueError("target is not clean")

    result["restored_sha256"] = helper(target, "sha256sum", ARCHIVE).split()[0]
    if result["restored_sha256"] != record["sha256"]:
        raise ValueError("archive checksum mismatch")
    
    helper(target, "pg_restore", "--exit-on-error", "--single-transaction", "-d", "conference_db", ARCHIVE)

    # В копии конфигурации еще указан DNS-адрес исходной базы.
    secret = item(target, "secret", "lab5-config")["data"]["config_vars.yaml"]
    config = base64.b64decode(secret).decode()
    source_host = f"@postgres.{SOURCE}.svc.cluster.local:"
    if config.count(source_host) != 1:
        raise ValueError("unexpected database host")
    
    config = config.replace(source_host, f"@postgres.{target}.svc.cluster.local:")
    kube(target, "patch", "secret", "lab5-config", "--type=merge", "--patch-file=/dev/stdin",
         data=json.dumps({"stringData": {"config_vars.yaml": config}}))

    kube(target, "scale", "deployment/api", "--replicas=1")
    kube(target, "rollout", "status", "deployment/api", "--timeout=150s")
    
    state = load_json(private / "state.json")
    with forward_api(target) as base:
        token = login(base, state, allow_registration=False)
        rows = request(base, f"/events/{record['event_id']}/talks", token=token)
    
    save_json(output / f"{target}-program.json", rows)
    
    program = [] if rows is None else rows
    if not isinstance(program, list):
        raise ValueError("invalid program response")

    api_ip = json.loads(kube(target, "get", "pods", "-l", "app=api", "-o", "json"))["items"][0]["status"]["podIP"]
    clients = sql(target, "SELECT DISTINCT host(client_addr) FROM pg_stat_activity WHERE client_addr IS NOT NULL")
    redis_clients = kube(target, "exec", "deploy/redis", "--", "redis-cli", "CLIENT", "LIST")
    if api_ip not in clients.splitlines() or f"addr={api_ip}:" not in redis_clients:
        raise ValueError("restored API connections mismatch")
    
    result.update(event_id=record["event_id"], talk_ids=sorted(row["id"] for row in program),
                  login_ok=True, api_connected_to_target_stores=True)
    return result, program


def by_id(row):
    return row["id"]


def restore(run, record, reference_path, private, output, *, allow_mismatch=False):
    reference = load_json(reference_path)
    target = f"restore-{run}-{secrets.token_hex(3)}"
    entry = {
        "backup": record["name"],
        "reference": reference_path.relative_to(ROOT).as_posix(),
        "namespace": target,
        "result": "error",
    }

    print(f"restoring to {target}", flush=True)
    entry["started_at"] = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    start = time.monotonic()
    try:
        result, program = restore_service(target, record, private, output)
        matches = sorted(program, key=by_id) == sorted(reference, key=by_id)
        entry["result"] = "match" if matches else "mismatch"
    finally:
        entry["elapsed_seconds"] = round(time.monotonic() - start, 3)
        entry["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        with (output / "runs.jsonl").open("a", encoding="utf-8") as journal:
            fcntl.flock(journal, fcntl.LOCK_EX)
            journal.write(json.dumps(entry) + "\n")
            journal.flush()

    result["program_matches"] = matches
    save_json(output / f"{target}.json", result)
    print(f"program {entry['result']}, talks: {len(program)}, elapsed: {entry['elapsed_seconds']} s")
    if not matches and not allow_mismatch:
        raise ValueError("restored program mismatch")
    return target


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("run", help="new run name, for example backup-demo")
    parser.add_argument("--restore-only", action="store_true", help="restore the existing v2 backup")
    args = parser.parse_args()
    run = args.run
    
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}[a-z0-9]|[a-z0-9]", run):
        parser.error("invalid run name")

    private = PRIVATE / run
    private.mkdir(parents=True, mode=0o700, exist_ok=True)
    output = ROOT / "evidence/backups" / run
    output.mkdir(parents=True, exist_ok=True)
    refs = ROOT / "evidence/programs" / run
    if args.restore_only:
        record = load_json(output / "backup_v2.json")
        if record["name"] != f"lab5-{run}-v2":
            raise ValueError("unexpected backup name")
        restore(run, record, refs / "program_v2.json", private, output)
        return

    with (PRIVATE / "archive.lock").open("a") as archive_lock, (private / "run.lock").open("a") as run_lock:
        fcntl.flock(archive_lock, fcntl.LOCK_EX)
        fcntl.flock(run_lock, fcntl.LOCK_EX)
        for version, step in enumerate(("create", "add-third"), 1):
            prepare(step, run, private)
            reference = load_json(refs / f"program_v{version}.json")
            record = backup(run, version, reference, output)
        restore(run, record, refs / "program_v2.json", private, output)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error))
