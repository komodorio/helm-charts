#!/usr/bin/env bats

@test "the chart accepts a digest in every image tag" {
    digest="sha256:$(printf 'a%.0s' {1..64})"
    chart="$(mktemp -d)"
    cp -R "$BATS_TEST_DIRNAME/../../charts/komodor-agent/." "$chart"
    sed -i.bak -E "s/^( +tag:).*/\1 1.0.0@$digest/" "$chart/values.yaml"

    manifests="$(helm template komodor-agent "$chart" --set apiKey=x --set clusterName=x \
        --set capabilities.admissionController.enabled=true \
        --set capabilities.kubectlProxy.enabled=true)"
    rm -rf "$chart"

    images="$(grep -E '^ *(- )?image: .*komodor-public/' <<<"$manifests")"
    [ -n "$images" ]
    [ -z "$(grep -v "@$digest" <<<"$images")" ]

    # Kubernetes rejects a label value that contains "@".
    versions="$(grep 'app.kubernetes.io/version:' <<<"$manifests")"
    grep -q '1\.0\.0$' <<<"$versions"
    [ -z "$(grep '@' <<<"$versions")" ]
}
