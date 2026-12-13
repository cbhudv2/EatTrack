#!/usr/bin/env bash
# GitHub runner only. All runtime secrets remain in protected temporary files.
set -Eeuo pipefail
umask 077
: "${VPS_HOST:?}" "${VPS_USER:?}" "${VPS_PORT:?}" "${VPS_SSH_PRIVATE_KEY:?}" "${VPS_KNOWN_HOSTS:?}"
: "${GHCR_TOKEN:?}" "${IMAGE_REF:?}" "${GITHUB_SHA:?}" "${GITHUB_ACTOR:?}"
[[ "$VPS_HOST" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*$ ]] || exit 2
[[ "$VPS_USER" =~ ^[a-z_][a-z0-9_-]*$ ]] || exit 2
[[ "$VPS_PORT" =~ ^[0-9]{1,5}$ && "$VPS_PORT" -gt 0 && "$VPS_PORT" -le 65535 ]] || exit 2
[[ "$GITHUB_SHA" =~ ^[a-f0-9]{40}$ ]] || exit 2
[[ "$IMAGE_REF" =~ ^ghcr\.io/[a-z0-9._-]+/eattrack:$GITHUB_SHA@sha256:[a-f0-9]{64}$ ]] || exit 2
[[ "$GITHUB_ACTOR" =~ ^[a-zA-Z0-9_-]+$ ]] || exit 2
root=/srv/apps/eattrack
remote=$root
temporary=$(mktemp -d "${RUNNER_TEMP:-/tmp}/eattrack-upload.XXXXXX")
cleanup() {
    rm -f -- "$temporary/id" "$temporary/known_hosts" \
        "$temporary/bundle/.env" "$temporary/bundle/deploy.sh" "$temporary/bundle/compose.yaml"
    rmdir -- "$temporary/bundle" "$temporary"
}
trap cleanup EXIT
mkdir "$temporary/bundle"
printf '%s\n' "$VPS_SSH_PRIVATE_KEY" > "$temporary/id"
printf '%s\n' "$VPS_KNOWN_HOSTS" > "$temporary/known_hosts"
chmod 600 "$temporary/id" "$temporary/known_hosts"
python scripts/prepare_runtime_env.py "$temporary/bundle/.env"
cp docker-compose.yml "$temporary/bundle/compose.yaml"
cp scripts/deploy.sh "$temporary/bundle/deploy.sh"
ssh_options=(-i "$temporary/id" -p "$VPS_PORT" -o StrictHostKeyChecking=yes
    -o "UserKnownHostsFile=$temporary/known_hosts" -o IdentitiesOnly=yes -o BatchMode=yes)
# Validated local arguments intentionally expand before SSH.
# shellcheck disable=SC2029
ssh "${ssh_options[@]}" "$VPS_USER@$VPS_HOST" \
    "umask 077; mkdir -p '$remote'; chmod 700 '$remote'"
printf -v transport '%q ' ssh "${ssh_options[@]}"
# Like Wardrobe, upload Compose/.env at the app root; never delete storage or old files.
rsync -az -e "$transport" "$temporary/bundle/" "$VPS_USER@$VPS_HOST:$remote/"
# Image, actor and paths are allowlisted before interpolation.
# shellcheck disable=SC2029
printf '%s' "$GHCR_TOKEN" | ssh "${ssh_options[@]}" "$VPS_USER@$VPS_HOST" \
    "bash '$remote/deploy.sh' '$IMAGE_REF' '$root' '$GITHUB_ACTOR'"
