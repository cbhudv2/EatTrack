#!/usr/bin/env bash
# Same rootless Docker endpoint and deployment helper as the working Wardrobe app.
set -Eeuo pipefail
umask 077
image=${1:?immutable image required}
root=${2:?application directory required}
actor=${3:?registry username required}
helper=${DEPLOY_HELPER:-/home/deploy/bin/deploy-app}
app=eattrack
[[ "$image" =~ ^ghcr\.io/[a-z0-9._-]+/eattrack:[a-f0-9]{40}@sha256:[a-f0-9]{64}$ ]] || exit 2
[[ "$root" =~ ^/[a-zA-Z0-9/_.-]+$ && "$root" != / ]] || exit 2
[[ "$actor" =~ ^[a-zA-Z0-9_-]+$ ]] || exit 2
[[ -f "$root/.env" && -f "$root/compose.yaml" && -x "$helper" ]] || exit 2
cd -- "$root"
chmod 600 .env
exec 9>.deploy.lock
flock -w 300 9
XDG_RUNTIME_DIR="/run/user/$(id -u)"
export XDG_RUNTIME_DIR
export DOCKER_HOST="unix://${XDG_RUNTIME_DIR}/docker.sock"
unset DOCKER_CONTEXT
# Keep the deployment user's normal Docker configuration, exactly as in the example.
previous_id=
attempted=0
# Invoked by the EXIT trap.
# shellcheck disable=SC2317,SC2329
finish() {
    local status=$? current_id current_image
    trap - EXIT
    set +e
    if (( status != 0 && attempted == 1 )); then
        current_id=$(docker inspect --format '{{.Id}}' eattrack 2>/dev/null)
        current_image=$(docker inspect --format '{{.Config.Image}}' eattrack 2>/dev/null)
        if [[ -n "$current_id" && "$current_id" != "$previous_id" && "$current_image" == "$image" ]]; then
            if "$helper" "$app" down; then
                printf '%s\n' 'Replacement failed; stopped through deploy-app. MongoDB volume preserved.' >&2
            else
                printf '%s\n' 'Could not stop the failed replacement; inspect the VPS container state.' >&2
            fi
        fi
        printf '%s\n' 'Deployment failed. MongoDB volume preserved; no automatic rollback attempted.' >&2
    fi
    docker logout ghcr.io >/dev/null 2>&1
    exit "$status"
}
trap finish EXIT
trap 'exit 143' TERM HUP
trap 'exit 130' INT
docker login ghcr.io --username "$actor" --password-stdin >/dev/null
docker info >/dev/null
previous_id=$(docker inspect --format '{{.Id}}' eattrack 2>/dev/null) || previous_id=
attempted=1
"$helper" "$app" deploy
deadline=$((SECONDS + 120))
while (( SECONDS < deadline )); do
    state=$(docker inspect --format \
        '{{.Config.Image}} {{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}missing{{end}}' \
        eattrack 2>/dev/null) || state=
    case "$state" in
        "$image running healthy")
            database_state=$(docker inspect --format \
                '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}missing{{end}}' \
                eattrack-mongodb 2>/dev/null) || database_state=
            [[ "$database_state" == 'running healthy' ]] || { sleep 2; continue; }
            printf 'APP_IMAGE=%s\n' "$image" > release.env.next
            mv -f -- release.env.next release.env
            printf '%s\n' 'Deployment healthy through deploy-app.'
            exit 0 ;;
        "$image exited "*|"$image dead "*|"$image restarting "*|"$image "*' unhealthy'|"$image "*' missing')
            break ;;
    esac
    sleep 2
done
printf '%s\n' 'Replacement did not become healthy within the deployment window.' >&2
exit 1
