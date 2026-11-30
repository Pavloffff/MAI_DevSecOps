#!/usr/bin/env bash
set -euo pipefail

commit=761a40c1f73a8a0c24beb93d88bdc3b67f4a7954
repo=https://github.com/Pavloffff/MAI_System_Design.git
cache=${XDG_CACHE_HOME:-$HOME/.cache}/mai-devsecops
source_dir="$cache/$commit"
lab="$source_dir/lab5"
scripts=$(cd "$(dirname "$0")" && pwd)
export LAB5_IMAGE=mai-devsecops-lab5:761a40c

if (( $# > 1 )) || [[ $# == 1 && $1 != --keep ]]; then
    echo "Usage: bash prepare_sources.sh [--keep]" >&2
    exit 2
fi

docker info >/dev/null
docker compose version >/dev/null

mkdir -p "$cache"
work=$(mktemp -d)
project="mai-lab5-${work##*.}"
compose=(docker compose --progress quiet --project-directory "$lab" -p "${project,,}"
         -f "$work/compose.yaml" -f "$scripts/lab5.compose.yaml")
started=false

cleanup() {
    if [[ $started == true ]]; then
        "${compose[@]}" down -v >&2
    fi
    rm -rf -- "$work"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Публикуем готовую копию в кеше только после полного checkout.
(
    flock 9
    if [[ ! -e "$source_dir" ]]; then
        checkout=$(mktemp -d "$cache/checkout.XXXXXXXX")
        trap 'rm -rf -- "$checkout"' EXIT
        git clone --quiet --filter=blob:none --no-checkout "$repo" "$checkout"
        git -C "$checkout" sparse-checkout set lab5
        git -C "$checkout" checkout --quiet --detach "$commit"
        mv -T -- "$checkout" "$source_dir"
    fi
) 9>"$cache/checkout.lock"

if [[ $(git -C "$source_dir" rev-parse HEAD) != "$commit" ]] ||
   [[ -n $(git -C "$source_dir" status --porcelain -- lab5) ]]; then
    echo "Source checkout mismatch" >&2
    exit 1
fi

if ! docker image inspect "$LAB5_IMAGE" >/dev/null 2>&1; then
    echo "Building lab5..." >&2
    docker build --quiet -f "$scripts/lab5.Dockerfile" -t "$LAB5_IMAGE" "$lab" >/dev/null
fi

# У каждого прогона свой том. PostgreSQL сам применяет schema.sql и data.sql.
sed '/^version:/d' "$lab/docker-compose.yaml" > "$work/compose.yaml"
started=true
"${compose[@]}" up -d --wait --wait-timeout 120 </dev/null >&2
address=$("${compose[@]}" port lab5 8080)
url="http://$address"
status=
for ((attempt=0; attempt<45; attempt++)); do
    status=$(curl --silent --output /dev/null --write-out '%{http_code}' --max-time 2 "$url/ping") || true
    [[ $status == 200 ]] && break
    sleep 1
done
if [[ $status != 200 ]]; then
    echo "API unavailable" >&2
    exit 1
fi

redis=$("${compose[@]}" exec -T redis redis-cli ping </dev/null)
[[ $redis == PONG ]] || { echo "Redis unavailable" >&2; exit 1; }

psql=("${compose[@]}" exec -T postgres psql -X -U postgres -d conference_db -v ON_ERROR_STOP=1)
version=$("${psql[@]}" -Atc 'SHOW server_version' </dev/null)
counts=$("${psql[@]}" -At -F ' ' -c "
SELECT (SELECT count(*) FROM users),
       (SELECT count(*) FROM events),
       (SELECT count(*) FROM talks),
       (SELECT count(*) FROM talks WHERE title = 'Проверка глазами участника');" </dev/null)

printf 'Коммит lab5: %s\n' "$commit"
printf 'API: GET %s/ping -> HTTP %s\n' "$url" "$status"
printf 'Redis: %s\nPostgreSQL: %s\n' "$redis" "$version"
printf 'users | events | talks | control_talk\n'
read -r users events talks control_talk <<< "$counts"
printf '%5s | %6s | %5s | %s\n' "$users" "$events" "$talks" "$control_talk"

if [[ $counts != '10 10 10 0' ]]; then
    echo "Unexpected seed data" >&2
    exit 1
fi

if [[ ${1:-} == --keep ]]; then
    printf 'Сервис доступен по адресу %s. Нажмите Enter для остановки.\n' "$url" >&2
    read -r || true
fi
