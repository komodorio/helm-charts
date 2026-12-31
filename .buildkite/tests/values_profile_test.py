import os
import re

import pytest
import yaml

from config import API_KEY, CHART_PATH, RELEASE_NAME
from helpers.helm_helper import helm_agent_template

TEMPLATES_DIR = os.path.join(CHART_PATH, "templates")
# the agent ConfigMap is named after the chart, everything else after the release
CONFIG_MAP_NAME = "komodor-agent-config"
FULLNAME = f"{RELEASE_NAME}-komodor-agent"
AGENT_SERVICE_ACCOUNT = FULLNAME

# Every value path "--set profile=cost" writes, as it appears in installed-values.yaml.
# A path is listed here whether or not the profile's value differs from the chart default:
# the profile pins it either way, and test_cost_profile_turns_off_every_profiled_key asserts
# the rendered result rather than the delta.
PROFILED_CAPABILITY_PATHS = [
    "capabilities.actions",
    "capabilities.crActions",
    "capabilities.rbac",
    "capabilities.rbacTempTokens",
    "capabilities.helm.enabled",
    "capabilities.events.create",
    "capabilities.nodeEnricher",
    "capabilities.logs.enabled",
    "capabilities.resourceInfo.enabled",
    "capabilities.telemetry.enabled",
    "capabilities.telemetry.deployOtelCollector",
    "capabilities.tunnel.enabled",
    "capabilities.tunnel.kubeapiserver.enabled",
    "capabilities.kubectlProxy.enabled",
    "capabilities.klaudiaIntegrationSync.enabled",
]

ALLOWED_RESOURCES_OFF = [
    "allowReadAll",
    "deployment", "statefulSet", "daemonSet", "rollout", "job", "cronjob", "node",
    "pod", "namespace",
    "replicaSet", "horizontalPodAutoscaler", "podDisruptionBudget", "priorityClass",
    "persistentVolume", "persistentVolumeClaim", "storageClass", "csiDriver", "csiNode",
    "csiStorageCapacity", "volumeAttachment",
    "limitRange", "resourceQuota", "event", "replicationController", "podTemplate",
    "controllerRevision", "runtimeClass", "lease", "certificateSigningRequest",
    "service", "endpoints", "endpointSlice", "ingress", "ingressClass", "networkPolicy",
    "secret", "configMap",
    "clusterRole", "clusterRoleBinding", "role", "roleBinding", "serviceAccount",
    "customResourceDefinition", "admissionRegistrationResources", "authorizationResources",
    "flowControlResources", "policyResources",
]

# Left at the chart default on purpose, so an operator can still shrink the install further.
# `metrics` is telegraf, which is the cost data itself, so it never comes off. `karpenter` is
# read access only: NodePools and NodeClaims explain why a node exists and what may replace it.
ALLOWED_RESOURCES_ON = ["metrics", "karpenter"]

KARPENTER_RESOURCES = [
    ("karpenter.sh", "nodepools"),
    ("karpenter.sh", "nodeclaims"),
    ("karpenter.sh", "nodeoverlays"),
    ("karpenter.k8s.aws", "ec2nodeclasses"),
    ("karpenter.azure.com", "aksnodeclasses"),
]

# The RBAC the cost pipeline needs, as (apiGroup, resource, required verbs). This is a floor on the
# agent ServiceAccount's *effective* permissions across every ClusterRole bound to it - not on the
# k8s-watcher role alone, which is what makes turning `node` off safe: the two metrics ClusterRoles
# bind the same SA and grant core nodes/pods/namespaces with no allowedResources gating.
#
# Concretely this protects: telegraf reading kubelet and cAdvisor; per-node pricing, which resolves
# from the node object telegraf sends; and the agent's own one-shot node list at startup, which is
# where cluster region and the node labels the backend derives the cloud provider from come from.
# Lose that last one and a customer's enterprise discount silently becomes zero.
COST_RBAC_FLOOR = [
    ("", "nodes", {"get", "list", "watch"}),
    ("", "pods", {"get", "list", "watch"}),
    ("", "namespaces", {"get", "list"}),
    ("", "nodes/stats", {"get", "list"}),
    ("", "nodes/proxy", {"get", "list"}),
    ("metrics.k8s.io", "pods", {"get", "list"}),
    ("metrics.k8s.io", "nodes", {"get", "list"}),
    ("autoscaling", "horizontalpodautoscalers", {"get", "list"}),
    # komodor_binpacking_state informers. list+watch or the informer never syncs and the input
    # produces no state at all, which is what happened for the first three cost releases.
    ("", "persistentvolumes", {"get", "list", "watch"}),
    ("", "persistentvolumeclaims", {"get", "list", "watch"}),
    ("policy", "poddisruptionbudgets", {"get", "list", "watch"}),
    ("apps", "deployments", {"list", "watch"}),
    ("apps", "replicasets", {"list", "watch"}),
    ("apps", "statefulsets", {"list", "watch"}),
    ("apps", "daemonsets", {"list", "watch"}),
    ("batch", "jobs", {"list", "watch"}),
    ("batch", "cronjobs", {"list", "watch"}),
]

ARGO_WORKFLOWS_OFF = ["workflows", "cronWorkflows", "workflowTemplates", "clusterWorkflowTemplates"]

# Workload reads the profile drops from the k8s-watcher role. deployments/statefulsets/daemonsets/
# rollouts/workflows are on the backend's owner_ref_verified allowlist, so their identity travels in
# the agent's own tag and nothing is lost. jobs/cronjobs are not, so their pods lose their service
# name - accepted, since a cost cluster has no komodor_service data to look up either way.
WATCHER_READS_DROPPED = [
    "deployments", "statefulsets", "daemonsets", "rollouts", "workflows", "cronworkflows",
    "jobs", "cronjobs",
    "namespaces",
]

# pods and nodes are deliberately absent: they survive the profile through rules this assertion
# does not scope to (the ungated core pods rule, and metrics.k8s.io), so they cannot fail here.
# validations_test.py already protects them, scoped by apiGroup and verbs.
#
# Only replicasets is left: it is the ungated entry that stops the apps rule rendering an empty
# resources list, so it is a structural guarantee rather than something the cost flows read.
# The cost pipeline's own floor is COST_RBAC_FLOOR, which is scoped to the ServiceAccount's
# effective permissions and still requires core pods and namespaces via the metrics ClusterRoles.
WATCHER_READS_KEPT = ["replicasets"]

# What the cost flows need and the profile must not touch.
COST_CAPABILITIES_ON = [
    "capabilities.metrics",
    "capabilities.admissionController.enabled",
    "capabilities.cost.hpa",
]

# Reads that oblige a template to include "applyProfile" first. Matched against template text
# with parentheses stripped, so "((.Values.capabilities).logs).enabled" matches too.
PROFILED_READS = [
    r"\.Values\.capabilities\.actions\b",
    r"\.Values\.capabilities\.crActions\b",
    r"\.Values\.capabilities\.helm\b",
    r"\.Values\.capabilities\.rbac\b",
    r"\.Values\.capabilities\.rbacTempTokens\b",
    r"\.Values\.capabilities\.nodeEnricher\b",
    r"\.Values\.capabilities\.logs\.enabled\b",
    r"\.Values\.capabilities\.events\.create\b",
    r"\.Values\.capabilities\.telemetry\.(enabled|deployOtelCollector)\b",
    r"\.Values\.capabilities\.tunnel\.(enabled|kubeapiserver)",
    r"\.Values\.capabilities\.kubectlProxy\.enabled\b",
    r"\.Values\.capabilities\.klaudiaIntegrationSync\.enabled\b",
    r"\.Values\.capabilities\.resourceInfo\b",
    r"\.Values\.components\.komodorDaemonWindows\.enabled\b",
    r"\.Values\.components\.komodorAgent\.watcher\.resources\b",
    r"\.Values\.allowedResources\b",
    # a whole profiled tree aliased into a variable or piped, e.g. {{- $caps := .Values.capabilities -}}
    r"\.Values\.(capabilities|components)\s*(-?\}\}|\|)",
]
PROFILED_READS_RE = re.compile("|".join(PROFILED_READS))
APPLY_PROFILE_RE = re.compile(r'include\s+"applyProfile"')


def render(extra=""):
    settings = f"--set apiKey={API_KEY} --set clusterName=profile-test --set site=us {extra}"
    output, exit_code = helm_agent_template(settings=settings)
    assert exit_code == 0, f"helm template failed, output: {output}"
    return manifests(output)


def manifests(output):
    """helm writes warnings to stdout, so keep only documents that look like manifests."""
    return [doc for doc in yaml.safe_load_all(output) if isinstance(doc, dict) and "kind" in doc]


def config_maps(docs):
    cm = next(
        d for d in docs
        if d["kind"] == "ConfigMap" and d["metadata"]["name"] == CONFIG_MAP_NAME
    )
    return (
        yaml.safe_load(cm["data"]["komodor-k8s-watcher.yaml"]),
        yaml.safe_load(cm["data"]["installed-values.yaml"]),
    )


def agent_sa_effective_permissions(docs):
    """Union of every rule in every ClusterRole bound to the agent ServiceAccount, keyed by
    (apiGroup, resource). Keying on the resource alone would conflate core/pods with
    metrics.k8s.io/pods and make the floor below pass when it should not."""
    sa = next(
        d["metadata"]["name"] for d in docs
        if d["kind"] == "ServiceAccount" and d["metadata"]["name"].endswith("-komodor-agent")
    )
    roles = {d["metadata"]["name"]: d for d in docs if d["kind"] == "ClusterRole"}
    bound = [
        d["roleRef"]["name"] for d in docs if d["kind"] == "ClusterRoleBinding"
        for subject in d.get("subjects") or []
        if subject.get("kind") == "ServiceAccount" and subject.get("name") == sa
    ]
    assert bound, f"no ClusterRole is bound to {sa}, so this asserted nothing"
    granted = {}
    for name in bound:
        for rule in (roles.get(name) or {}).get("rules") or []:
            for group in rule.get("apiGroups") or []:
                for resource in rule.get("resources") or []:
                    granted.setdefault((group, resource), set()).update(rule.get("verbs") or [])
    return granted


def watcher_rules(docs):
    return [
        rule
        for doc in docs
        if doc["kind"] == "ClusterRole" and doc["metadata"]["name"].endswith("-k8s-watcher")
        for rule in doc.get("rules") or []
    ]


def watcher_granted_resources(docs):
    granted = {resource for rule in watcher_rules(docs) for resource in rule.get("resources") or []}
    assert granted, "no k8s-watcher ClusterRole rules were rendered, so this asserted nothing"
    return granted


def lookup(tree, dotted):
    for key in dotted.split("."):
        tree = tree[key]
    return tree


def null_paths(tree, prefix):
    found = []
    for key, value in (tree or {}).items():
        path = f"{prefix}.{key}"
        if value is None:
            found.append(path)
        elif isinstance(value, dict):
            found += null_paths(value, path)
    return found


@pytest.fixture(scope="module")
def cost_render():
    return render("--set profile=cost")


@pytest.fixture(scope="module")
def default_render():
    return render()


@pytest.fixture(scope="module")
def forced_on_render():
    """profile=cost with every key the profile writes explicitly set to true first."""
    forced = " ".join(f"--set {path}=true" for path in PROFILED_CAPABILITY_PATHS)
    # klaudiaIntegrationSync.enabled=true makes publicApiKey required, so supply one - the point
    # of this render is the profile's precedence, not the chart's validations
    return render(f"--set profile=cost --set publicApiKey={API_KEY} {forced}")


class TestProfileIsInertByDefault:
    def test_profiled_keys_keep_their_chart_defaults(self, default_render):
        _, installed = config_maps(default_render)
        assert lookup(installed, "capabilities.actions") is True
        assert lookup(installed, "capabilities.helm.enabled") is True
        assert lookup(installed, "allowedResources.allowReadAll") is True
        assert installed["profile"] == ""

    def test_resource_info_is_written_into_the_agent_config(self, default_render):
        """
        HC-4's key lands in the agent config file, which remote config merges over at startup - so
        on a default install this is a default Komodor can still override, and it defaults to true
        because remote config enables resource-info for every agent anyway. An operator can still
        set it false; that only stops being advisory under profile=cost, which additionally emits
        KOMOKW_RESOURCE_INFO_ENABLED to beat the merge.
        """
        agent_config, _ = config_maps(default_render)
        assert agent_config["resourceInfo"]["enabled"] is True
        agent_config, _ = config_maps(render("--set capabilities.resourceInfo.enabled=false"))
        assert agent_config["resourceInfo"]["enabled"] is False

    @pytest.mark.parametrize("value", [
        "nope",
        "Cost",   # the value is case sensitive
        "false",  # helm reads this as a bool; it is a profile name, not a way to disable one
        "true",
        "1",
    ])
    def test_an_unrecognised_profile_is_rejected(self, value):
        """
        The check lives in the helper, not in validations.yaml. Helm renders deepest-path-first,
        so validations.yaml is not the first template and a bad value would otherwise surface as
        a raw "incompatible types for comparison" from _profile.tpl. A falsy value silently
        installing a full agent is the failure that actually costs something.
        """
        output, exit_code = helm_agent_template(
            settings=f"--set apiKey={API_KEY} --set clusterName=c --set site=us --set profile={value}"
        )
        assert exit_code != 0, f"profile={value} rendered instead of failing"
        assert "profile must be" in output, output

    @pytest.mark.parametrize("extra", ["", '--set profile=""', "--set profile=null"])
    def test_an_empty_profile_is_the_default_install(self, extra):
        _, installed = config_maps(render(extra))
        assert installed["allowedResources"]["allowReadAll"] is True


class TestCostProfile:
    @pytest.mark.parametrize("path", PROFILED_CAPABILITY_PATHS)
    def test_cost_profile_turns_off_every_profiled_key(self, cost_render, path):
        _, installed = config_maps(cost_render)
        assert lookup(installed, path) is False

    @pytest.mark.parametrize("key", ALLOWED_RESOURCES_OFF)
    def test_cost_profile_turns_off_the_unused_resource_kinds(self, cost_render, key):
        agent_config, installed = config_maps(cost_render)
        assert installed["allowedResources"][key] is False
        # allowedResources is dumped verbatim into the agent's own config file
        assert agent_config["resources"][key] is False

    @pytest.mark.parametrize("key", ALLOWED_RESOURCES_ON)
    def test_cost_profile_keeps_the_resource_kinds_the_cost_flows_read(self, cost_render, key):
        _, installed = config_maps(cost_render)
        assert installed["allowedResources"][key] is True

    def test_cost_profile_turns_off_every_argo_workflows_key(self, cost_render):
        _, installed = config_maps(cost_render)
        argo = installed["allowedResources"]["argoWorkflows"]
        for key in ARGO_WORKFLOWS_OFF:
            assert argo[key] is False

    @pytest.mark.parametrize("resource", WATCHER_READS_DROPPED)
    def test_cost_profile_drops_the_workload_read_grants(self, cost_render, resource):
        """
        Turning the config key off is not enough - the k8s-watcher role has to stop granting the
        read, which is what stops the informer.

        Note this is the watcher role only. Every agent workload shares one ServiceAccount, and
        the two metrics ClusterRoles independently grant it `get` on the apps and batch kinds, so
        what the profile actually removes cluster-wide is `list`/`watch`. Only the argoproj.io
        kinds disappear from the ServiceAccount entirely.
        """
        assert resource not in watcher_granted_resources(cost_render)

    @pytest.mark.parametrize("resource", WATCHER_READS_KEPT)
    def test_cost_profile_keeps_the_reads_the_cost_flows_still_need(self, cost_render, resource):
        assert resource in watcher_granted_resources(cost_render)

    def test_cost_profile_leaves_only_the_right_sizing_mutating_grants(self, cost_render):
        """
        rollouts carried a `patch` verb alongside its read, so dropping the read drops a mutating
        grant too. What must survive is HPA and KEDA right-sizing, which the profile keeps on
        purpose - so assert the exact set rather than just the absence of rollouts.
        """
        mutating = {"create", "update", "patch", "delete", "deletecollection"}
        surviving = {
            (tuple(rule.get("apiGroups") or []), tuple(sorted(rule.get("resources") or [])))
            for rule in watcher_rules(cost_render)
            if mutating & set(rule.get("verbs") or [])
        }
        assert surviving == {
            (("autoscaling",), ("horizontalpodautoscalers",)),
            (("keda.sh",), ("scaledjobs", "scaledobjects")),
        }, surviving

    def test_cost_profile_drops_the_argoproj_rules_entirely(self, cost_render):
        argo = [r for r in watcher_rules(cost_render) if "argoproj.io" in (r.get("apiGroups") or [])]
        assert argo == [], f"argoproj.io rules survive the cost profile: {argo}"

    def test_cost_profile_is_reported_to_the_backend(self, cost_render):
        """
        This chart's half of a cross-repo contract, and the only half testable here.

        resources-api skips its reconcilers for a cost cluster by reading exactly this value -
        `GetInstallProfile()` looks up installed-values.profile (komodorio/mono#30520). Stop
        emitting it and the filter silently stops matching: every reconciler resumes against
        cost clusters and asks them for kinds this profile no longer grants, which 403s and
        aborts the komodor_service batch so nothing is ever marked deleted.

        installed-values.yaml is a verbatim dump of .Values, so this holds today by accident of
        `--set profile=cost` rather than by anything deliberate. Pin it.
        """
        _, installed = config_maps(cost_render)
        assert installed["profile"] == "cost"

    @pytest.mark.parametrize("group,resource,verbs", COST_RBAC_FLOOR)
    def test_cost_profile_keeps_the_rbac_the_cost_pipeline_needs(self, cost_render, group, resource, verbs):
        """
        The profile exists to shrink the agent, not to break cost collection. Assert the floor on
        the ServiceAccount's effective permissions rather than on any single ClusterRole.
        """
        granted = agent_sa_effective_permissions(cost_render).get((group, resource), set())
        missing = verbs - granted
        assert not missing, f"profile=cost drops {sorted(missing)} on {group or 'core'}/{resource}"

    def test_cost_profile_keeps_node_reads_despite_turning_the_node_kind_off(self, cost_render):
        """
        `allowedResources.node: false` stops the watcher's node informer. It must NOT stop the
        agent listing a node at startup: that call populates clusterregion and nodelabels, and the
        backend resolves the cloud provider - and the enterprise discount - from those labels.

        This holds because the metrics ClusterRoles are gated on capabilities.metrics rather than
        on allowedResources, so it would break the moment someone gates them differently.
        """
        _, installed = config_maps(cost_render)
        assert installed["allowedResources"]["node"] is False

        granted = agent_sa_effective_permissions(cost_render)
        assert {"get", "list"} <= granted.get(("", "nodes"), set()), \
            "the agent can no longer list nodes, so nodelabels will be empty and the provider " \
            "will resolve to KUBERNETES with a silently zeroed enterprise discount"

    def test_cost_profile_turns_off_resource_info_in_the_agent_config(self, cost_render):
        agent_config, _ = config_maps(cost_render)
        assert agent_config["resourceInfo"]["enabled"] is False

    @pytest.mark.parametrize("path", COST_CAPABILITIES_ON)
    def test_cost_profile_keeps_the_cost_capabilities_on(self, cost_render, path):
        _, installed = config_maps(cost_render)
        assert lookup(installed, path) is True

    @pytest.mark.parametrize("group,resource", KARPENTER_RESOURCES)
    def test_cost_profile_grants_read_only_access_to_karpenter(self, cost_render, group, resource):
        granted = agent_sa_effective_permissions(cost_render)
        assert granted.get((group, resource)) == {"get", "list", "watch"}

    def test_cost_profile_grants_karpenter_reads_when_the_value_is_missing(self):
        """`helm upgrade --reuse-values` from an older chart renders without the key; null does the same."""
        docs = render("--set profile=cost --set allowedResources.karpenter=null")
        assert agent_sa_effective_permissions(docs).keys() >= set(KARPENTER_RESOURCES)

    def test_karpenter_reads_can_be_turned_off_under_the_cost_profile(self):
        docs = render("--set profile=cost --set allowedResources.karpenter=false")
        groups = {group for group, _ in agent_sa_effective_permissions(docs)}
        assert groups.isdisjoint(group for group, _ in KARPENTER_RESOURCES)

    def test_cost_profile_leaves_custom_read_api_groups_to_the_operator(self):
        docs = render("--set profile=cost --set allowedResources.customReadAPIGroups={sparkoperator.k8s.io}")
        _, installed = config_maps(docs)
        assert installed["allowedResources"]["customReadAPIGroups"] == ["sparkoperator.k8s.io"]

    def test_cost_profile_can_still_be_shrunk_further(self):
        docs = render("--set profile=cost --set capabilities.metrics=false")
        _, installed = config_maps(docs)
        assert installed["capabilities"]["metrics"] is False

    def test_cost_profile_drops_the_workloads_it_disables(self, cost_render, default_render):
        gone = [
            ("ClusterRole", f"{FULLNAME}-node-enricher"),
            ("Service", f"{FULLNAME}-otel-collector"),
        ]
        default_names = {(d["kind"], d["metadata"]["name"]) for d in default_render}
        cost_names = {(d["kind"], d["metadata"]["name"]) for d in cost_render}
        for kind, name in gone:
            assert (kind, name) in default_names, \
                f"{kind}/{name} does not render by default either, so this asserted nothing"
            assert (kind, name) not in cost_names, f"{kind}/{name} still rendered under profile=cost"

    def test_cost_profile_forces_resource_info_off_with_an_env_var(self, cost_render, default_render):
        """
        capabilities.resourceInfo.enabled only reaches the agent's ConfigMap, and the agent merges
        the backend's remote config over that at startup (viper.MergeConfig, same layer, merged
        last). Remote config is mandatory - a failed fetch exits the process - and it always
        enables resource-info, so the ConfigMap value alone is inert. An env var sits in a higher
        viper layer and wins.

        Emitted on an explicit false only. The default is true, so a default install emits nothing
        and Komodor keeps remote control, which is what komodorio/planning#241 wanted. profile=cost
        sets the key false, and so can an operator - either way it now actually takes effect.
        """
        def watcher_env(docs):
            deployment = next(
                d for d in docs
                if d["kind"] == "Deployment" and d["metadata"]["name"] == FULLNAME
            )
            watcher = next(
                c for c in deployment["spec"]["template"]["spec"]["containers"]
                if c["name"] == "k8s-watcher"
            )
            return {e["name"]: e.get("value") for e in watcher.get("env", [])}

        assert watcher_env(cost_render).get("KOMOKW_RESOURCE_INFO_ENABLED") == "false"
        assert "KOMOKW_RESOURCE_INFO_ENABLED" not in watcher_env(default_render), \
            "a default install must keep letting remote config decide"

        explicit_off = render("--set capabilities.resourceInfo.enabled=false")
        assert watcher_env(explicit_off).get("KOMOKW_RESOURCE_INFO_ENABLED") == "false", \
            "an operator setting the key false must actually get resource-info off"

    def test_cost_profile_leaves_workload_sizing_alone(self, cost_render, default_render):
        """
        Requests and limits are the operator's to set - utilities/memory-planning exists to tell
        them what to put there - so the profile does not write them. A cost install that wants a
        smaller watcher passes the value itself.
        """
        def containers(docs):
            deployment = next(
                d for d in docs
                if d["kind"] == "Deployment" and d["metadata"]["name"] == FULLNAME
            )
            return {c["name"]: c for c in deployment["spec"]["template"]["spec"]["containers"]}

        cost, default = containers(cost_render), containers(default_render)
        for name in ("k8s-watcher", "supervisor"):
            assert cost[name]["resources"] == default[name]["resources"], \
                f"profile=cost changed {name} resources"

        watcher = cost["k8s-watcher"]["resources"]
        assert watcher["limits"] == {"cpu": 2, "memory": "8Gi"}
        assert watcher["requests"] == {"cpu": 0.25, "memory": "256Mi"}

    def test_a_cost_install_can_still_lower_the_watcher_memory_limit(self):
        docs = render(
            "--set profile=cost "
            "--set components.komodorAgent.watcher.resources.limits.memory=2Gi"
        )
        deployment = next(
            d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == FULLNAME
        )
        watcher = next(
            c for c in deployment["spec"]["template"]["spec"]["containers"]
            if c["name"] == "k8s-watcher"
        )
        assert watcher["resources"]["limits"]["memory"] == "2Gi"
        go_mem_limit = next(e for e in watcher["env"] if e["name"] == "GOMEMLIMIT")["value"]
        assert go_mem_limit == "1843MiB", "GOMEMLIMIT no longer follows the configured limit"

    def test_cost_profile_wins_over_an_explicit_set(self):
        """The one place a profile differs from an equivalent values file."""
        docs = render("--set profile=cost --set capabilities.kubectlProxy.enabled=true")
        names = {(d["kind"], d["metadata"]["name"]) for d in docs}
        assert ("Deployment", f"{FULLNAME}-proxy") not in names
        _, installed = config_maps(docs)
        assert installed["capabilities"]["kubectlProxy"]["enabled"] is False

    @pytest.mark.parametrize("path", PROFILED_CAPABILITY_PATHS)
    def test_cost_profile_turns_a_key_off_even_when_it_was_set_on(self, forced_on_render, path):
        """
        Asserting `is False` against a key whose chart default is already false proves nothing.
        This renders with every profiled key forced true, so each assertion can only pass
        because the profile wrote it.
        """
        _, installed = config_maps(forced_on_render)
        assert lookup(installed, path) is False

    def test_cost_profile_keeps_the_cost_workloads(self, cost_render):
        kinds = {(d["kind"], d["metadata"]["name"]) for d in cost_render}
        assert ("Deployment", FULLNAME) in kinds
        assert ("Deployment", f"{FULLNAME}-metrics") in kinds
        assert ("Deployment", f"{FULLNAME}-admission-controller") in kinds

    @pytest.mark.parametrize("name", [f"{FULLNAME}-daemon", f"{FULLNAME}-daemon-windows"])
    def test_cost_profile_keeps_every_telegraf_daemonset(self, cost_render, name):
        """The Windows daemonset is the only cost collection a Windows node gets."""
        kinds = {(d["kind"], d["metadata"]["name"]) for d in cost_render}
        assert ("DaemonSet", name) in kinds

    def test_cost_profile_windows_daemonset_still_runs_telegraf(self, cost_render):
        """A rendered DaemonSet proves nothing if the metrics container dropped out of it."""
        daemon = next(
            d for d in cost_render
            if d["kind"] == "DaemonSet" and d["metadata"]["name"] == f"{FULLNAME}-daemon-windows"
        )
        metrics = next(
            c for c in daemon["spec"]["template"]["spec"]["containers"] if c["name"] == "metrics"
        )
        assert any("telegraf" in part for part in metrics["command"])

    def test_cost_profile_asks_komodor_for_the_reduced_input_set(self, cost_render, default_render):
        """
        Both the init container and the sidecar fetch the telegraf config, so both have to ask for
        the same component. The name must match the config directory in
        services/agents-service/pkg/remote_config_telegraf/configs, and agents-service must know it
        before this ships: an unknown component is a 400, which telegraf_init panics on.
        """
        def components(docs, workload):
            deployment = next(
                d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == workload
            )
            spec = deployment["spec"]["template"]["spec"]
            containers = spec["containers"] + spec.get("initContainers", [])
            return [
                e["value"]
                for c in containers
                for e in c.get("env") or []
                if e["name"] == "KOMOKW_COMPONENT"
            ]

        metrics = f"{FULLNAME}-metrics"
        assert components(cost_render, metrics) == ["komodor-agent-metrics-cost"] * 2
        assert components(default_render, metrics) == ["komodor-agent-metrics"] * 2

    def test_cost_profile_grants_no_wildcard_or_empty_rules(self, cost_render):
        bound = {
            d["roleRef"]["name"]
            for d in cost_render
            if d["kind"] == "ClusterRoleBinding"
            and any(
                s.get("kind") == "ServiceAccount" and s["name"] == AGENT_SERVICE_ACCOUNT
                for s in d.get("subjects") or []
            )
        }
        assert bound, "no ClusterRole is bound to the agent ServiceAccount, so this asserted nothing"
        for doc in cost_render:
            if doc["kind"] != "ClusterRole" or doc["metadata"]["name"] not in bound:
                continue
            for rule in doc.get("rules") or []:
                groups = rule.get("apiGroups") or []
                resources = rule.get("resources") or []
                assert not ("*" in groups and "*" in resources), \
                    f"{doc['metadata']['name']} still grants */*: {rule}"
                assert resources or rule.get("nonResourceURLs"), \
                    f"{doc['metadata']['name']} renders a rule with no resources: {rule}"


class TestProfileSurvivesAwkwardValues:
    """
    The helper writes through `set`, which needs a real map at every level, and rewrites
    capabilities.helm, which may still be a bare bool from before the map migration.
    """

    @pytest.mark.parametrize("extra", [
        # already fails to render without the profile too, so the helper's guard is what keeps
        # it working rather than a regression it has to avoid
        "--set allowedResources.argoWorkflows=null",
    ])
    def test_profile_renders(self, extra):
        output, exit_code = helm_agent_template(
            settings=f"--set apiKey={API_KEY} --set clusterName=c --set site=us --set profile=cost {extra}"
        )
        assert exit_code == 0, f"profile=cost failed to render with {extra}: {output}"

    def test_legacy_bool_helm_is_still_migrated_under_the_profile(self):
        """
        capabilities.helm was a bare bool before the map migration, and the helper writes to it
        with `set`, which needs a map - hence the migrateHelmValues call inside applyProfile.

        Helm 4 refuses to replace a declared table with a scalar and just warns, so on helm 4
        this asserts the value stays a concrete map. On helm 3, where the override does take
        effect, it is the migration inside the helper that keeps the render working.
        """
        output, exit_code = helm_agent_template(
            settings=f"--set apiKey={API_KEY} --set clusterName=c --set site=us --set profile=cost",
            values_file="capabilities:\n  helm: true\n",
        )
        assert exit_code == 0, f"profile=cost failed on a legacy bool capabilities.helm: {output}"
        _, installed = config_maps(manifests(output))
        assert installed["capabilities"]["helm"] == {"enabled": False, "readonly": False}


class TestInstalledValuesStayConcrete:
    """
    installed-values.yaml is sent to Komodor and type-asserted there. A null under capabilities
    reads as "capability on" and silently disables right-sizing, so a profile must set concrete
    values and never delete a key.
    """

    @pytest.mark.parametrize("extra", ["", "--set profile=cost"])
    @pytest.mark.parametrize("tree", ["capabilities", "allowedResources"])
    def test_no_nulls(self, extra, tree):
        _, installed = config_maps(render(extra))
        assert null_paths(installed[tree], tree) == []


class TestApplyProfileRunsFirstEverywhere:
    """
    Helm renders templates deepest-path-first and then reverse-alphabetically, so which
    template observes the profile first is an accident of directory naming: add
    templates/windows/foo.yaml and it sorts after templates/watcher/ and reads pre-profile
    values. Rather than track which templates read what, every rendered template runs the
    helper as its first action - then render order cannot matter at all.

    Partials are excluded because helm never renders a file whose basename starts with "_";
    an include there would be dead code.
    """

    @staticmethod
    def _rendered_templates():
        for root, _, names in os.walk(TEMPLATES_DIR):
            for name in names:
                if not name.startswith("_"):
                    yield os.path.join(root, name)

    @staticmethod
    def _first_action(text):
        """Offset of the first template action, skipping any leading template comments."""
        pos = 0
        while True:
            match = re.compile(r"\{\{").search(text, pos)
            if match is None:
                return None
            after = text[match.end():].lstrip("-").lstrip()
            if after.startswith("/*"):
                close = text.find("*/", match.end())
                if close == -1:
                    return match.start()
                pos = close
                continue
            return match.start()

    def test_every_rendered_template_starts_with_the_helper(self):
        problems = []
        checked = 0
        for path in self._rendered_templates():
            checked += 1
            text = open(path).read()
            rel = os.path.relpath(path, TEMPLATES_DIR)
            include = APPLY_PROFILE_RE.search(text)
            if include is None:
                problems.append(f"{rel}: never includes applyProfile")
                continue
            first = self._first_action(text)
            if first is not None and first < include.start() - len('{{- include "'):
                problems.append(f"{rel}: runs something before applyProfile")
        assert checked > 20, "template directory looks wrong, this asserted almost nothing"
        assert problems == [], (
            "every rendered template must run applyProfile first, or it can read a "
            f"pre-profile value: {problems}"
        )

    def test_partials_do_not_carry_a_dead_include(self):
        """
        helm skips files whose basename starts with "_", so an include at the top of a partial
        never runs. templates/watcher/_containers.tpl has exactly that for migrateHelmValues;
        this test keeps the profile helper from growing the same dead wiring.
        """
        for root, _, names in os.walk(TEMPLATES_DIR):
            for name in names:
                if not name.startswith("_"):
                    continue
                text = open(os.path.join(root, name)).read()
                for line in text.splitlines():
                    if 'include "applyProfile"' in line and "define" not in text[:text.index(line)][-200:]:
                        break
                else:
                    continue
        # a partial may legitimately include the helper *inside* a define; only a top-level
        # include is dead, and there are none today
        top_level = []
        for root, _, names in os.walk(TEMPLATES_DIR):
            for name in names:
                if not name.startswith("_"):
                    continue
                path = os.path.join(root, name)
                text = open(path).read()
                head = text.split('{{- define', 1)[0]
                if 'include "applyProfile"' in head:
                    top_level.append(os.path.relpath(path, TEMPLATES_DIR))
        assert top_level == [], f"dead top-level include in partials (helm never runs them): {top_level}"
