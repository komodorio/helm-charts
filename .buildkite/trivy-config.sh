#!/usr/bin/env bash
# IaC scan (komodorio/infra#944): `trivy config` on the rendered charts, failing
# only on HIGH/CRITICAL findings the PR's merge base doesn't already have.
# Existing findings (broad watcher RBAC etc.) don't re-fail here.
# Non-master builds only (see pipeline.yml): helm-charts builds the pushed branch, not the PR. Local: BASE=origin/master .buildkite/trivy-config.sh
set -euo pipefail

IMAGE="aquasec/trivy:0.76.2@sha256:8f6bb947dbc528902e11f2f5be52f7b519f6a39d5d148f41166f2040499768fb"
# Values the charts refuse to render without; a chart that fails to render is
# skipped by trivy with only a warning, so that fails the step below.
HELM_SET="apiKey=trivy,clusterName=trivy"

repo_root="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
cd "$repo_root"

if [[ -n "${BASE:-}" ]]; then
  base="$(git rev-parse "$BASE")"
else
  base_branch="${BUILDKITE_PULL_REQUEST_BASE_BRANCH:-master}"
  # Buildkite clones --depth 1 --single-branch: fetch the base into its tracking
  # ref explicitly, then deepen until the merge base exists.
  git fetch -q origin "+refs/heads/$base_branch:refs/remotes/origin/$base_branch"
  git fetch -q --unshallow 2>/dev/null || git fetch -q --deepen=200 || true
  base="$(git merge-base "origin/$base_branch" HEAD)"
fi

# scan <checkout>: "<key>\t<details>" per finding. Keys have no line numbers.
scan() {
  local out err
  out="$(mktemp)"; err="$(mktemp)"
  docker run --rm -v "$1:/repo:ro" -v helm-charts-trivy-cache:/root/.cache "$IMAGE" \
    config --severity HIGH,CRITICAL --skip-check-update --helm-set "$HELM_SET" \
    --format json /repo/charts >"$out" 2>"$err" \
    || { cat "$err" >&2; echo "trivy failed on $1" >&2; exit 2; }
  if grep -q 'Skipping chart' "$err"; then
    grep 'Skipping chart' "$err" >&2; echo "A chart failed to render; fix it or extend HELM_SET." >&2; exit 2
  fi
  jq -r '.Results[]? | .Target as $t | .Misconfigurations[]? |
    "\([.ID, $t, (.CauseMetadata.Resource // ""), .Message] | join(" | "))\t\(.Severity) \(.ID) \(.Message) @ charts/\($t):\(.CauseMetadata.StartLine // "?") — fix: \(.Resolution)"' "$out"
  rm -f "$out" "$err"
}

base_dir="$repo_root/.trivy-base"
keys="$(mktemp)"
cleanup() { git worktree remove --force "$base_dir" 2>/dev/null || rm -rf "$base_dir"; }
trap 'cleanup; rm -f "$keys"' EXIT
cleanup
git worktree add -q --detach "$base_dir" "$base"

echo "--- :shield: trivy config on charts/ (base $(git rev-parse --short "$base"))"
scan "$base_dir" | sort | cut -f1 >"$keys"
echo "  $(wc -l <"$keys" | tr -d ' ') existing HIGH/CRITICAL findings at base (not gated)"
# A key seen more often at head than at base is new. FILENAME, not NR==FNR, so
# an empty base still works.
new="$(scan "$repo_root" | sort \
  | awk -F'\t' 'FILENAME == ARGV[1] { old[$0]++; next } seen[$1]++ >= old[$1] { print $2 }' "$keys" -)"

if [[ -z "$new" ]]; then
  echo "--- :white_check_mark: No new HIGH/CRITICAL misconfigurations."
  exit 0
fi
echo "+++ :x: New HIGH/CRITICAL misconfigurations"
echo "$new"
cat <<'EOF'

Fix them, or if this is an approved exception, add an inline ignore in the
template (komodorio/infra#944):
  # trivy:ignore:<ID>   # <why>, approved in komodorio/infra#<n>
EOF
exit 1
