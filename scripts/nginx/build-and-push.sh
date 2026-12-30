#!/usr/bin/env bash
set -euo pipefail

# check if docker buildx is available
if ! docker buildx version &> /dev/null; then
    echo "docker buildx could not be found, please install it"
    exit 1
fi

# Authenticate with AWS ECR & Docker Hub
komo ci docker-login --hub-login true --ecr-login true

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DOCKERFILE="${SCRIPT_DIR}/Dockerfile"

# Extract nginx version from the Dockerfile (single source of truth).
# Reject multistage (>1 `FROM nginx:` lines) and unexpected suffixes
# (` AS build`, `@sha256:...`, etc.).
matches="$(grep -cE '^FROM[[:space:]]+nginx:' "${DOCKERFILE}" || true)"
if [ "${matches}" != "1" ]; then
    echo "ERROR: expected exactly one 'FROM nginx:...' line in ${DOCKERFILE}, found ${matches}" >&2
    exit 1
fi
NGINX_VERSION="$(sed -nE 's/^FROM[[:space:]]+nginx:([A-Za-z0-9._-]+)[[:space:]]*$/\1/p' "${DOCKERFILE}")"
if [ -z "${NGINX_VERSION}" ]; then
    echo "ERROR: 'FROM nginx:' line in ${DOCKERFILE} has an unexpected suffix (e.g. ' AS <stage>' or '@sha256:...'). Use a bare 'FROM nginx:<tag>' line." >&2
    exit 1
fi
# Optional `ARG REVISION=<x>` republishes the same nginx version as `<version>-<x>`.
REVISION="$(sed -nE 's/^ARG[[:space:]]+REVISION=([A-Za-z0-9._-]+)[[:space:]]*$/\1/p' "${DOCKERFILE}")"
IMAGE_TAG="${NGINX_VERSION}${REVISION:+-${REVISION}}"

# Never overwrite a tag that a released chart uses: customers run it, and its signature covers the current digest.
git fetch -q origin master 'refs/tags/komodor-agent/*:refs/tags/komodor-agent/*'
rc=0
# shellcheck disable=SC2046
git grep -qE "tag: ${IMAGE_TAG//./\\.}\$" FETCH_HEAD $(git tag -l 'komodor-agent/*') -- charts/komodor-agent/values.yaml || rc=$?
if [ "${rc}" != "1" ]; then # 1 means no match
    echo "ERROR: nginx tag ${IMAGE_TAG} is already used by a released chart (git grep exit ${rc}). Bump 'ARG REVISION' in ${DOCKERFILE} and the tag in values.yaml." >&2
    exit 1
fi

# Create/use buildx builder for multi-platform builds
BUILDER_NAME="nginx-multiarch"
if ! docker buildx inspect "${BUILDER_NAME}" &> /dev/null; then
    docker buildx create --name "${BUILDER_NAME}" --use
else
    docker buildx use "${BUILDER_NAME}"
fi

# Build and push multi-arch image to both registries
docker buildx build \
    --platform linux/amd64,linux/arm64 \
    --tag "public.ecr.aws/komodor-public/nginx:${IMAGE_TAG}" \
    --tag "komodorio/nginx:${IMAGE_TAG}" \
    --push \
    "${SCRIPT_DIR}"
