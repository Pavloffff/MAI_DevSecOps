#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
export PATH="$HOME/.local/bin:$PATH"
export KUBECONFIG="$HOME/.kube/mai-lab5.yaml"
k=(kubectl --context kind-mai-lab5)
server=velero/velero:v1.16.2
plugin=velero/velero-plugin-for-aws:v1.12.2
store=chrislusf/seaweedfs:4.17

for image in "$server" "$plugin" "$store"; do
    docker image inspect "$image" >/dev/null 2>&1 || docker pull "$image"
done
kind load docker-image --name mai-lab5 "$server" "$plugin" "$store"

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
umask 077
# Используем клиент из того же образа, что и сервер Velero.
container=$(docker create "$server" /velero version)
if ! docker cp "$container:/velero" "$work/velero"; then
    docker rm "$container" >/dev/null
    exit 1
fi
docker rm "$container" >/dev/null
v=("$work/velero" --kubecontext kind-mai-lab5)
chmod +x "$work/velero"

"${k[@]}" create ns mai-backups --dry-run=client -o yaml | "${k[@]}" apply -f -
s=("${k[@]}" -n mai-backups)
if [[ -z $("${s[@]}" get secret s3-identity --ignore-not-found -o name) ]]; then
    key=$(openssl rand -hex 32)
    printf '{"identities":[{"name":"velero","credentials":[{"accessKey":"lab5","secretKey":"%s"}],"actions":["Admin","Read","Write","List","Tagging"]}]}' "$key" > "$work/identities.json"
    "${s[@]}" create secret generic s3-identity --from-file="$work/identities.json"
fi

"${s[@]}" apply -f "$root/k8s/backup/object_store.yaml"
"${s[@]}" rollout status deployment/object-store --timeout=180s
# Создание уже существующего bucket идемпотентно в SeaweedFS.
printf 's3.bucket.create -name backups\n' | "${s[@]}" exec -i deploy/object-store -- weed shell

if [[ -z $("${k[@]}" -n velero get deployment velero --ignore-not-found -o name) ]]; then
    "${s[@]}" get secret s3-identity -o jsonpath='{.data.identities\.json}' | base64 -d |
        python3 -c 'import json,sys; c=json.load(sys.stdin)["identities"][0]["credentials"][0]; print("[default]", "aws_access_key_id="+c["accessKey"], "aws_secret_access_key="+c["secretKey"], sep="\n")' > "$work/credentials"

    "${v[@]}" install --provider aws --plugins "$plugin" --bucket backups \
        --secret-file "$work/credentials" --use-node-agent --use-volume-snapshots=false \
        --uploader-type kopia --pod-volume-operation-timeout 4m \
        --backup-location-config region=us-east-1,s3ForcePathStyle=true,s3Url=http://object-store.mai-backups.svc:8333 --wait
fi

"${k[@]}" -n velero rollout status daemonset/node-agent --timeout=180s
"${k[@]}" -n velero wait --for=jsonpath='{.status.phase}'=Available backupstoragelocation/default --timeout=180s
"${k[@]}" -n lab5 apply -f "$root/k8s/backup/archive.yaml"
"${k[@]}" -n lab5 wait --for=condition=Ready pod/lab5-archive --timeout=120s
# Только объекты приложения и Pod с готовой выгрузкой попадают в копию.
"${k[@]}" -n lab5 label deployment/api deployment/postgres deployment/redis \
    service/api service/postgres service/redis secret/lab5-config lab5-backup=include --overwrite
