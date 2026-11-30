import argparse
import fcntl
import json
import os
import re
import secrets
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlencode

from check_kubernetes import forward_api, request


ROOT = Path(__file__).resolve().parents[1]
TITLES = (
    "Резервная копия базы",
    "Восстановление программы",
    "Проверка глазами участника",
)
EVENT = "Практика восстановления PostgreSQL"


def save_json(path, data):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.write("\n")
    os.replace(file.name, path)


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def login(base, state, allow_registration):
    account = state["account"]
    auth = request(base, "/users/login", account)
    if not auth["status"] and allow_registration:
        request(base, "/users", {
            **account, "name": "Иван", "surname": "Учебный",
            "phone": f"+79{secrets.randbelow(10**9):09d}",
        })
        auth = request(base, "/users/login", account)

    if not auth["status"] or not auth["token"]:
        raise ValueError("Login failed")
    
    return auth["token"]


def get_event(base, state, state_file, token):
    if "event_id" in state:
        return state["event_id"]

    if "user_id" in state:
        # После обрыва POST /events мог уже записать конференцию. У прогона свой пользователь.
        user_id = int(state["user_id"])
        
        query = f"SELECT id FROM events WHERE user_id = {user_id}"
        result = subprocess.check_output([
            "kubectl", "--kubeconfig", str(Path.home() / ".kube/mai-lab5.yaml"),
            "--context", "kind-mai-lab5", "-n", "lab5", "exec", "deploy/postgres", "--",
            "psql", "-XAt", "-U", "postgres", "-d", "conference_db", "-c", query,
        ], text=True).strip()
        
        if result:
            state["event_id"] = int(result)
            save_json(state_file, state)
            
            return state["event_id"]
    else:
        query = urlencode({"email": state["account"]["email"]})
        user = request(base, "/users?" + query, token=token)
        state["user_id"] = user["id"]
        save_json(state_file, state)

    event = request(base, "/events", {
        "title": EVENT, "description": "Учебная конференция по DevSecOps",
        "event_type": "public", "place": "МАИ", "user_id": state["user_id"],
        "start_time": "2027-03-15T09:00:00Z", "end_time": "2027-03-15T18:00:00Z",
    }, token)
    state["event_id"] = event["id"]
    
    save_json(state_file, state)
    
    return event["id"]


def update_program(base, state, token, count, previous):
    event_id = state["event_id"]
    path = f"/events/{event_id}/talks"
    rows = request(base, path, token=token) or []
    titles = [row["title"] for row in rows]
    
    if len(set(titles)) != len(titles) or not set(titles) <= set(TITLES[:count]):
        raise ValueError("Unexpected program")
    
    for saved in previous:
        if saved not in rows:
            raise ValueError("First two talks changed")

    for index, title in enumerate(TITLES[:count]):
        if title in titles:
            continue
    
        hour = 10 + index
    
        request(base, "/talks", {
            "title": title, "user_id": state["user_id"], "event_id": event_id,
            "start_time": f"2027-03-15T{hour}:00:00Z", "end_time": f"2027-03-15T{hour}:45:00Z",
        }, token)

    rows = request(base, path, token=token)
    if (not isinstance(rows, list) or sorted(row["title"] for row in rows) != sorted(TITLES[:count])
            or len({row["id"] for row in rows}) != count
            or any(row["event_id"] != event_id or row["user_id"] != state["user_id"] for row in rows)
            or any(saved not in rows for saved in previous)):
        raise ValueError("Program mismatch")
    
    return rows


def prepare(step, run, private):
    output = ROOT / "evidence" / "programs" / run
    first = output / "program_v1.json"
    target = first if step == "create" else output / "program_v2.json"
 
    if step == "add-third" and not first.is_file():
        raise ValueError("Run create first")
 
    if target.exists():
        print(f"Already saved: {target.relative_to(ROOT)}")
        return

    state_file = private / "state.json"
    if not state_file.exists():
        if step != "create":
            raise ValueError("Missing run credentials")
 
        save_json(state_file, {"account": {
            "email": f"program-{secrets.token_hex(8)}@example.org",
            "password": secrets.token_urlsafe(24),
        }})

    state = load_json(state_file)
    previous = load_json(first) if step == "add-third" else []
 
    if step == "add-third" and (len(previous) != 2 or set(row["title"] for row in previous) != set(TITLES[:2])):
        raise ValueError("Invalid first reference")

    with forward_api() as base:
        token = login(base, state, allow_registration="user_id" not in state)
        event_id = get_event(base, state, state_file, token)
        rows = update_program(base, state, token, 2 if step == "create" else 3, previous)

    output.mkdir(parents=True, exist_ok=True)
 
    save_json(target, rows)
 
    print(f"Конференция {event_id}, докладов: {len(rows)}")
    for row in rows:
        print(f'{row["id"]}: {row["title"]}')
 
    print(target.relative_to(ROOT))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=["create", "add-third"])
    parser.add_argument("run", help="Run name, for example demo")
    args = parser.parse_args()
    
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", args.run):
        parser.error("Invalid run name")

    private = Path.home() / ".local/state/mai-devsecops/programs" / args.run
    private.mkdir(parents=True, exist_ok=True, mode=0o700)
    
    with (private / "run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prepare(args.step, args.run, private)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
