#!/usr/bin/env bats

setup() {
    SCRIPT="$(realpath "$BATS_TEST_DIRNAME/../pipeline_scripts/publish_helm_charts.sh")"
    WORK="$(mktemp -d)"
    mkdir "$WORK/bin"
    printf '#!/bin/sh\n[ "$3" = komodor-agent-version ] && echo "$VERSION"\n' >"$WORK/bin/buildkite-agent"
    # Stops the script at the registry login, before it signs or publishes.
    printf '#!/bin/sh\ncat charts/komodor-agent/*; exit 42\n' >"$WORK/bin/komo"
    chmod +x "$WORK"/bin/*
    export PATH="$WORK/bin:$PATH" BUILDKITE_TRIGGERED_FROM_BUILD_ID=x
    export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t

    git init -q "$WORK/repo"
    cd "$WORK/repo"
    git checkout -q -b master
    mkdir -p charts/komodor-agent
    commit_chart tagged
    git tag komodor-agent/1.0.0-RC1
    commit_chart newer
    git update-ref refs/remotes/origin/master HEAD
    commit_chart unmerged
    git tag komodor-agent/1.0.0
    git checkout -q refs/remotes/origin/master
}

teardown() {
    cd / && rm -rf "$WORK"
}

commit_chart() {
    printf 'version: 0.0.0\ncontent: %s\n' "$1" >charts/komodor-agent/Chart.yaml
    git add . && git commit -qm "$1"
}

@test "Publishes the tagged commit when master is newer" {
    VERSION=1.0.0-RC1 run "$SCRIPT"
    [ "$status" -eq 42 ]
    [[ "$output" == *"version: 1.0.0-RC1"* ]]
    [[ "$output" == *"content: tagged"* ]]
}

@test "Refuses a tag that is not on master" {
    VERSION=1.0.0 run "$SCRIPT"
    [ "$status" -eq 1 ]
    [[ "$output" == *"is not on master"* ]]
}

@test "Refuses a version without a tag" {
    VERSION=9.9.9 run "$SCRIPT"
    [ "$status" -eq 1 ]
    [[ "$output" == *"does not exist"* ]]
}
