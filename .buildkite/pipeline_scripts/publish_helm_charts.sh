#!/usr/bin/env bash
set -ex

SCRIPT_DIR=$(dirname $(realpath "$0"))
source "$SCRIPT_DIR/common.sh"

get_branch_to_release() {
    set +e
    branch_to_release=$(buildkite-agent meta-data get "rc-tag" --job ${PARENT_JOB_ID})
    if [ $? -ne 0 ]; then
        branch_to_release="master"
    else
        branch_to_release="komodor-agent/${branch_to_release}"
    fi
    set -e
    echo $branch_to_release
}

configure_git() {
    git config user.email buildkite@users.noreply.github.com
    git config user.name buildkite
    git fetch --tags

    branch_to_checkout=$(get_branch_to_release)
    git merge-base --is-ancestor "${branch_to_checkout}" refs/remotes/origin/master # sign only what was merged to master
    git checkout "${branch_to_checkout}"
}

configure_git

# The helm-charts-release pipeline runs this script. The version comes from the helm-charts build that triggered it.
NEW_VERSION=$(buildkite-agent meta-data get "komodor-agent-version" --build "$BUILDKITE_TRIGGERED_FROM_BUILD_ID")
[[ "$NEW_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-RC[0-9]+)?$ ]] # it goes into sed below
git rev-parse --verify "refs/tags/komodor-agent/${NEW_VERSION}" # bump_version.sh pushed this tag

# Chance the version of the komodor-agent chart *locally* and push it to the repo (not pushing this to the remote!!!)
sed -i -e "s/version.*/version: $NEW_VERSION/g" charts/komodor-agent/Chart.yaml

# These functions come from common.sh, sourced before the checkout above, because older RC tags do not have them.
komo ci docker-login
install_cosign
sign_chart_images

GITHUB_PAGES_REPO=${GITHUB_PAGES_REPO} ./publish.sh