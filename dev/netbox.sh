#!/bin/bash
# Local NetBox with this plugin on http://127.0.0.1:8003
#   netbox.sh up | down | test | manage <args> | logs
set -euo pipefail
cd "$(dirname "$0")"

BASE=docker.io/netboxcommunity/netbox:v4.7.7-5.1.2
IMAGE=localhost/netbox-ptouch-dev
POD=netbox-ptouch-dev

if [[ ${1:-} == ci ]]; then
    POD="ptouch-ci-$$"
    printf 'FROM %s\nCOPY . /src\nRUN /usr/local/bin/uv pip install /src\n' "$BASE" |
        podman build -t "$POD" -f - ..
    podman run --rm --network none --entrypoint python "$POD" -c '
from importlib.metadata import version
for package in ("segno", "Pillow", "Django"):
    print(f"{package}=={version(package)}")
' > "${RUNNER_TEMP:?}/ptouch-requirements.txt"
    podman pod create --name "$POD" --network none
    trap 'podman pod rm -f "$POD"' EXIT
    podman run -d --pod "$POD" -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_USER=netbox docker.io/library/postgres:17
    podman run -d --pod "$POD" docker.io/valkey/valkey:8-alpine
    podman run --rm --pod "$POD" -e DB_USER=netbox -e DB_NAME=netbox -e DB_HOST=127.0.0.1 \
        -e REDIS_HOST=127.0.0.1 -e REDIS_CACHE_HOST=127.0.0.1 -e SECRET_KEY="$(openssl rand -hex 32)" \
        -e API_TOKEN_PEPPER_1="$(openssl rand -hex 32)" -v "$PWD/plugins.py":/etc/netbox/config/plugins.py:ro \
        --entrypoint python "$POD" manage.py test netbox_ptouch --noinput
    exit
fi

if [ ! -f .env ]; then
    umask 077
    {
        echo "DB_HOST=127.0.0.1"
        echo "DB_NAME=netbox"
        echo "DB_USER=netbox"
        echo "DB_PASSWORD=$(openssl rand -hex 16)"
        echo "REDIS_HOST=127.0.0.1"
        echo "REDIS_CACHE_HOST=127.0.0.1"
        echo "SECRET_KEY=$(openssl rand -hex 32)"
        echo "API_TOKEN_PEPPER_1=$(openssl rand -hex 32)"
        echo "SUPERUSER_NAME=admin"
        echo "SUPERUSER_EMAIL=admin@example.com"
        echo "SUPERUSER_PASSWORD=$(openssl rand -hex 12)"
        echo "SKIP_SUPERUSER=false"
        echo "PYTHONPATH=/plugin"
    } > .env
fi

case "${1:-}" in
    up)
        . ./.env
        printf 'FROM %s\nRUN /usr/local/bin/uv pip install "segno>=1.6"\n' $BASE | podman build -t $IMAGE -
        podman pod create --name $POD -p 127.0.0.1:8003:8080
        podman run -d --pod $POD --name $POD-db -e POSTGRES_DB="$DB_NAME" -e POSTGRES_USER="$DB_USER" \
            -e POSTGRES_PASSWORD="$DB_PASSWORD" docker.io/library/postgres:17
        podman run -d --pod $POD --name $POD-redis docker.io/valkey/valkey:8-alpine
        podman run -d --pod $POD --name $POD-app --env-file .env -v "$PWD/..":/plugin:ro \
            -v "$PWD/plugins.py":/etc/netbox/config/plugins.py:ro $IMAGE
        ;;
    down) podman pod rm -f $POD ;;
    logs) podman logs --tail 50 $POD-app ;;
    test) podman exec $POD-app python manage.py test netbox_ptouch --keepdb --noinput "${@:2}" ;;
    manage) podman exec -i $POD-app python manage.py "${@:2}" ;;
    *) sed -n '2,4p' "$0"; exit 1 ;;
esac
