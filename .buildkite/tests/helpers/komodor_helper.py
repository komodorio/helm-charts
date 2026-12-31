import requests
import time
from config import API_KEY, PUBLIC_API_BASE_URL, PUBLIC_API_KEY
from helpers.utils import mask_keys


def create_komodor_uid(kind, name, namespace, cluster_name):
    return f"{kind}|{cluster_name}|{namespace}|{name}"


def query_backend(url, agent_api_key=False):
    payload={}
    headers = {
        'Accept': 'application/json',
    }
    if agent_api_key:
        headers['x-api-key'] = API_KEY
    else:
        headers['x-api-key'] = PUBLIC_API_KEY
        headers['x-app-key'] = 'API'

    response = requests.request("GET", url, headers=headers, data=payload)
    return response


def wait_for_deploy_event(cluster_name, namespace, deployment, from_epoch, retries=10, sleep_time=5):
    for attempt in range(1, retries + 1):
        response = requests.post(
            f"{PUBLIC_API_BASE_URL}/api/v2/services/k8s-events/search",
            headers={"X-API-KEY": PUBLIC_API_KEY},
            json={
                "scope": {"cluster": cluster_name, "namespace": namespace, "service": deployment, "kind": "Deployment"},
                "props": {"type": "deploy", "fromEpoch": from_epoch, "toEpoch": int(time.time())},
            },
            timeout=30,
        )
        print(f"Deploy event search {attempt}/{retries}: status={response.status_code} "
              f"request_id={response.headers.get('x-request-id')} body={mask_keys(response.text[:500])}")
        if response.status_code == 200 and response.json()["data"]["events"]:
            break
        time.sleep(sleep_time)
    return response


def query_backend_with_retry(url, retries=3, sleep_time=5, object_to_wait_for=None):
    for i in range(retries):
        response = query_backend(url)
        if (response.status_code == 200 and
                (not object_to_wait_for or len(response.json().get(object_to_wait_for, [])) > 0)):
            return response

        time.sleep(sleep_time)

    print(f"Failed to get desired response from backend after {retries} retries,\nresponse: {response}")
    return  response
