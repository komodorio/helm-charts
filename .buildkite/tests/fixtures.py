import pytest
from kubernetes import client, config
from helpers.utils import cmd
from helpers.helm_helper import helm_agent_uninstall
from config import NAMESPACE, RELEASE_NAME


@pytest.fixture(scope="module")
def setup_cluster(request):
    cluster_name = "test"

    node = ""
    if hasattr(request, "param"):
        node = f"--image=kindest/node:v{request.param}"

    # Clean up any existing cluster before creating a new one
    cmd(f"kind delete cluster --name {cluster_name}")

    cmd(f"kind create cluster --name {cluster_name} {node} --wait 5m")
    config.load_kube_config(context=f"kind-{cluster_name}")
    cmd("kubectl apply -f ./test-data")
    yield
    cmd(f"kind delete cluster --name {cluster_name}")


@pytest.fixture
def kube_client():
    return client.CoreV1Api()


def print_agent_state():
    cmd(f"kubectl get pods -n {NAMESPACE} -o wide")
    cmd(f"kubectl get events -n {NAMESPACE} --sort-by=.lastTimestamp")
    cmd(f"kubectl logs -n {NAMESPACE} deployment/{RELEASE_NAME}-komodor-agent -c k8s-watcher --tail=100")


@pytest.fixture(scope="function", autouse=True)
def cleanup_agent_from_cluster(request):
    yield
    if getattr(request.node, "call_failed", False) and "setup_cluster" in request.fixturenames:
        print_agent_state()

    # Skip teardown for tests marked with 'no_cleanup'
    # To skip cleanup, add the following decorator to the test: @pytest.mark.no_agent_cleanup
    if request.node.get_closest_marker("no_agent_cleanup"):
        return

    helm_agent_uninstall()
    cmd(f"kubectl delete namespace {NAMESPACE}")
