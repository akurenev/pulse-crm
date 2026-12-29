#!/bin/sh
# Start the real entrypoint on an empty, private PostgreSQL. No host ports or CRM secrets.
set -eu
if [ "$#" -ne 1 ] || [ -z "$1" ] || [ "${1#-}" != "$1" ]; then
    echo "Usage: $0 IMAGE" >&2
    exit 2
fi
docker image inspect "$1" >/dev/null
network=
postgres=
web=
cleanup() {
    if [ -n "$web" ]; then docker rm -fv "$web" >/dev/null || true; fi
    if [ -n "$postgres" ]; then docker rm -fv "$postgres" >/dev/null || true; fi
    if [ -n "$network" ]; then docker network rm "$network" >/dev/null || true; fi
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
network=$(docker network create --internal "pulse-smoke-$$")
postgres=$(docker run -d --network "$network" --network-alias db \
    --tmpfs /var/lib/postgresql/data:rw,nosuid,nodev,size=256m \
    -e POSTGRES_DB=pulse_test -e POSTGRES_HOST_AUTH_METHOD=trust postgres:17-alpine)

wait_for() {
    remaining=$1
    container=$2
    shift 2
    until docker exec "$container" "$@" >/dev/null 2>&1; do
        if [ "$remaining" -le 0 ] || [ "$(docker inspect -f '{{.State.Running}}' "$container")" != true ]; then
            docker logs --tail 40 "$container" >&2
            exit 1
        fi
        remaining=$((remaining - 1))
        sleep 1
    done
}
wait_for 30 "$postgres" pg_isready -h localhost -U postgres -d pulse_test
web=$(docker run -d --pull=never --network "$network" --health-interval=2s \
    -e PULSE_ENVIRONMENT=test -e PORT=8123 -e 'PULSE_ALLOWED_HOSTS=["crm.example.test"]' \
    -e PULSE_DATABASE_URL=postgresql+psycopg://postgres@db/pulse_test \
    -e PULSE_RUN_MIGRATIONS=true -e PULSE_JOB_RUNNER_ENABLED=true "$1")
wait_for 90 "$web" python -I /app/scripts/container_health.py --ready
docker exec "$web" python -I /app/scripts/container_health.py --ready
docker exec "$web" python -m alembic -c /app/backend/alembic.ini check
# Docker can still be waiting for the first scheduled probe when the app is ready.
for attempt in 1 2 3 4 5 6; do
    if [ "$(docker inspect -f '{{.State.Health.Status}}' "$web")" = healthy ]; then
        echo "Docker HEALTHCHECK passed"
        exit 0
    fi
    sleep 2
done
echo "Docker HEALTHCHECK did not become healthy" >&2
exit 1
