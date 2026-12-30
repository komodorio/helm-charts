#!/usr/bin/env bats

load '../pipeline_scripts/common.sh'

setup() {
    SIGNED="$(mktemp)"
    RENDERED='          image: public.ecr.aws/komodor-public/komodor-agent:1.0.0
        - image: "public.ecr.aws/komodor-public/telegraf:v2-alpine"
          image: public.ecr.aws/komodor-public/komodor-agent:1.0.0
          image: alpine:latest'

    helm() { echo "$RENDERED"; }
    regctl() { echo "sha256:${3##*/}"; }
    cosign() {
        local ref="${*: -1}"
        case "$1" in
            sign) echo "$ref" >>"$SIGNED" ;;
            verify) grep -qxF "$ref" "$SIGNED" ;;
        esac
    }
}

teardown() {
    rm -f "$SIGNED"
}

@test "Signs each Komodor image once, by digest" {
    run sign_chart_images
    [ "$status" -eq 0 ]
    [ "$(wc -l <"$SIGNED")" -eq 2 ]
    [ "$(grep -c '^public.ecr.aws/komodor-public/[a-z-]*@sha256:' "$SIGNED")" -eq 2 ]
}

@test "Skips images that are already signed" {
    sign_chart_images
    run sign_chart_images
    [ "$status" -eq 0 ]
    [ "$(wc -l <"$SIGNED")" -eq 2 ]
}

@test "Fails when signing fails" {
    cosign() { return 1; }
    run sign_chart_images
    [ "$status" -ne 0 ]
}

@test "Fails when a digest cannot be read" {
    regctl() { return 1; }
    run sign_chart_images
    [ "$status" -ne 0 ]
    [ ! -s "$SIGNED" ]
}

@test "Fails when the chart does not render" {
    helm() { echo "$RENDERED"; return 1; }
    run sign_chart_images
    [ "$status" -ne 0 ]
}

@test "Fails when the chart has no Komodor images" {
    RENDERED="image: alpine:latest"
    run sign_chart_images
    [ "$status" -ne 0 ]
}
