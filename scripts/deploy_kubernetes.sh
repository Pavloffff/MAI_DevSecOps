#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
export PATH="$HOME/.local/bin:$PATH"
export KUBECONFIG="$HOME/.kube/mai-lab5.yaml"
cluster=mai-lab5
commit=761a40c1f73a8a0c24beb93d88bdc3b67f4a7954
lab="${XDG_CACHE_HOME:-$HOME/.cache}/mai-devsecops/$commit/lab5"
k=(kubectl --context "kind-$cluster" --namespace lab5)

if [[ ! -d "$lab" ]] || ! docker image inspect mai-devsecops-lab5:761a40c >/dev/null 2>&1; then
    bash "$root/scripts/prepare_sources.sh"
fi
if [[ $(git -C "$lab" rev-parse HEAD) != "$commit" || -n $(git -C "$lab" status --porcelain -- .) ]]; then
    echo "source checkout mismatch" >&2
    exit 1
fi

if ! kind get clusters | grep -Fxq "$cluster"; then
    mkdir -p "$(dirname "$KUBECONFIG")"
    kind create cluster --name "$cluster" --image kindest/node:v1.32.2 --wait 120s
fi
kind export kubeconfig --name "$cluster" --kubeconfig "$KUBECONFIG"

# В кластер переносим исполняемый файл с библиотеками, без компилятора и SDK.
docker build --quiet -t mai-lab5-runtime:761a40c - < "$root/k8s/runtime.Dockerfile" >/dev/null
for image in postgres:16-alpine redis:7-alpine; do
    docker image inspect "$image" >/dev/null 2>&1 || docker pull "$image"
done
kind load docker-image --name "$cluster" mai-lab5-runtime:761a40c postgres:16-alpine redis:7-alpine

"${k[@]}" apply -f "$root/k8s/namespace.yaml"
"${k[@]}" create configmap lab5-seed \
    --from-file="01_schema.sql=$lab/schema.sql" --from-file="02_data.sql=$lab/data.sql" \
    --dry-run=client -o yaml | "${k[@]}" apply -f -

# Повторное развертывание должно использовать прежний пароль базы на томе.
if [[ -z $("${k[@]}" get secret lab5-config --ignore-not-found -o name) ]]; then
    work=$(mktemp -d)
    trap 'rm -rf -- "$work"' EXIT
    password=$(openssl rand -hex 24)
    printf '%s' "$password" > "$work/postgres_password"
    sed -e "s|postgres:postgres@postgres:|postgres:$password@postgres.lab5.svc.cluster.local:|" \
        -e "s|CHANGE_ME|$(openssl rand -hex 32)|" "$lab/configs/config_vars.yaml" > "$work/config_vars.yaml"
    "${k[@]}" create secret generic lab5-config \
        --from-file="$work/postgres_password" --from-file="$work/config_vars.yaml"
fi

"${k[@]}" apply -f "$root/k8s/pgdata.yaml" -f "$root/k8s/postgres.yaml" -f "$root/k8s/redis.yaml"
for service in postgres redis; do
    "${k[@]}" rollout status "deployment/$service" --timeout=180s
done
"${k[@]}" apply -f "$root/k8s/api.yaml"
"${k[@]}" rollout status deployment/api --timeout=180s
"${k[@]}" get deployments,pvc
