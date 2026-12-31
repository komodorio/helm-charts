#!/usr/bin/env bash
set -ex

SCRIPT_DIR=$(dirname $(realpath "$0"))
source "$SCRIPT_DIR/common.sh"

# The helm-charts-release pipeline runs this script. The version comes from the helm-charts build that triggered it.
NEW_VERSION=$(buildkite-agent meta-data get "komodor-agent-version" --build "$BUILDKITE_TRIGGERED_FROM_BUILD_ID")
[[ "$NEW_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-RC[0-9]+)?$ ]] # it goes into sed below

# Publish the commit that bump_version.sh tagged, because master can be newer. Sign only what was merged to master.
RELEASE_TAG="refs/tags/komodor-agent/${NEW_VERSION}"
git merge-base --is-ancestor "$RELEASE_TAG" refs/remotes/origin/master ||
    { echo "ERROR: $RELEASE_TAG does not exist or is not on master" >&2; exit 1; }
git checkout "$RELEASE_TAG"

# Chance the version of the komodor-agent chart *locally* and push it to the repo (not pushing this to the remote!!!)
sed -i -e "s/version.*/version: $NEW_VERSION/g" charts/komodor-agent/Chart.yaml

# These functions come from common.sh, sourced before the checkout above, because older RC tags do not have them.
komo ci docker-login
install_cosign
sign_chart_images

GITHUB_PAGES_REPO=${GITHUB_PAGES_REPO} ./publish.sh