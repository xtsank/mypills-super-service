#!/bin/sh
# Run the existing k6 scenario against the running WebLab 5 stand.
set -eu
cd "$(dirname "$0")/.."

dc() {
    if [ -n "${WEB5_PROJECT:-}" ]; then
        docker compose -p "$WEB5_PROJECT" -f docker-compose.yaml -f docker-compose.lab5.yaml "$@"
    else
        docker compose -f docker-compose.yaml -f docker-compose.lab5.yaml "$@"
    fi
}

warmup=${WARMUP_SECONDS:-30}
duration=${MEASURE_SECONDS:-600}
case "$warmup:$duration" in
    *[!0-9:]*|0:*|*:0) echo "Durations must be positive integers" >&2; exit 2 ;;
esac
nginx=$(dc ps -q nginx)
if [ -z "$nginx" ]; then
    echo "Сначала запустите стенд: docker compose -f docker-compose.yaml -f docker-compose.lab5.yaml up -d" >&2
    exit 1
fi
project=$(docker inspect --format '{{ index .Config.Labels "com.docker.compose.project" }}' "$nginx")
web_address=$(dc port nginx 80)
app_port=$(dc exec -T app sh -c 'printf "%s" "$SERVER_PORT"')
# Reuse the catalog without importing or overwriting fixtures in the user's DB.
medicine=$(dc exec -T db sh -ec 'exec psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atqc "SELECT id FROM medicine ORDER BY id LIMIT 1"')
if [ -z "$medicine" ]; then
    echo "В каталоге нет лекарств: добавьте препарат через интерфейс перед запуском нагрузки." >&2
    exit 1
fi
out="$PWD/benchmark-results/web5-live-$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir -p "$out"
printf 'Текущий стенд: %s. Нагрузка: 16 GET/с + 4 PATCH/с. Прогрев: %s с, измерение: %s с.\n' "$project" "$warmup" "$duration"
printf 'Grafana: http://%s/monitoring/?from=now-15m&to=now&var-lab5_source=lab5-prometheus&refresh=10s\n' "$web_address"

set +e
docker run --rm --network "${project}_default" --user "$(id -u):$(id -g)" \
    -e "WARMUP_SECONDS=$warmup" -e "MEASURE_SECONDS=$duration" \
    -e "APP_PORT=$app_port" -e "MEDICINE_ID=$medicine" \
    -v "$PWD/lab5/load.js:/load.js:ro" -v "$out:/results" \
    grafana/k6:1.6.1 run --out json=/results/samples.jsonl \
    --summary-export=/results/k6-summary.json /load.js
rc=$?
set -e
if [ -s "$out/k6-summary.json" ]; then
    python3 - "$out/k6-summary.json" <<'PYTHON'
import json
from pathlib import Path
import sys

path = Path(sys.argv[1])
data = json.loads(path.read_text())
data.get("setup_data", {}).pop("token", None)
path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
PYTHON
fi
if [ -s "$out/samples.jsonl" ]; then
    python3 scripts/summarize-web5.py "$out/samples.jsonl" "$duration" > "$out/summary.md"
    cat "$out/summary.md"
fi
printf '\nРезультаты: %s\n' "$out"
exit "$rc"
