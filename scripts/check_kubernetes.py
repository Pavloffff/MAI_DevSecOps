import json
import re
import secrets
import select
import subprocess
from contextlib import contextmanager
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener


@contextmanager
def forward_api(namespace="lab5"):
    command = [
        "kubectl", "--kubeconfig", str(Path.home() / ".kube/mai-lab5.yaml"),
        "--context", "kind-mai-lab5", "-n", namespace, "port-forward",
        "--address", "127.0.0.1", "service/api", ":8080",
    ]
    
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as process:
        try:
            if not select.select([process.stdout], [], [], 30)[0]:
                raise RuntimeError("port forward timed out")
            
            match = re.search(r"Forwarding from 127\.0\.0\.1:(\d+)", process.stdout.readline())
            if not match:
                raise RuntimeError("port forward failed")
            
            yield "http://127.0.0.1:" + match[1]
        
        finally:
            process.terminate()


def request(base, path, body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token

    payload = json.dumps(body).encode() if body is not None else None
    req = Request(base + path, data=payload, headers=headers)
    
    with build_opener(ProxyHandler({})).open(req, timeout=15) as response:
        print(f"request: {req.get_method()} {path}: HTTP {response.status}")
        return json.load(response)


def check_program(base):
    account = {
        "email": f"lab5-{secrets.token_hex(8)}@example.org",
        "password": secrets.token_urlsafe(24),
    }
    user = request(base, "/users", {
        **account, "name": "Иван", "surname": "Учебный",
        "phone": f"+79{secrets.randbelow(10**9):09d}",
    })
    login = request(base, "/users/login", account)
    
    if login.get("status") is not True or not login.get("token"):
        raise RuntimeError("login failed")
    
    token = login["token"]

    event = request(base, "/events", {
        "title": "Проверка стенда lab5", "description": "Проверка развертывания в Kubernetes",
        "event_type": "public", "place": "МАИ", "user_id": user["id"],
        "start_time": "2027-03-15T09:00:00Z", "end_time": "2027-03-15T18:00:00Z",
    }, token)

    title = "Запуск сервиса в Kubernetes"
    talk = request(base, "/talks", {
        "title": title, "user_id": user["id"], "event_id": event["id"],
        "start_time": "2027-03-15T10:00:00Z", "end_time": "2027-03-15T10:45:00Z",
    }, token)
    
    program = request(base, f"/events/{event['id']}/talks", token=token)
    
    expected = (talk["id"], title, event["id"], user["id"])
    actual = [(row["id"], row["title"], row["event_id"], row["user_id"]) for row in program or []]
    if actual != [expected]:
        raise RuntimeError("program mismatch")

    print(f"event {event['id']}, talk {talk['id']}: {title}")


if __name__ == "__main__":
    with forward_api() as url:
        check_program(url)
