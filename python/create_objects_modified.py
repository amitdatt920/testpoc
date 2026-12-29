import os
import json
import requests
import urllib3

from urllib.parse import quote
from requests.auth import HTTPBasicAuth

# =========================================================
# SSL Configuration
# =========================================================

# Testing only. In production, use certificate verification.
urllib3.disable_warnings(
    urllib3.exceptions.InsecureRequestWarning
)

# =========================================================
# SOLACE CONNECTION CONFIGURATION
# =========================================================

SOLACE_HOST = os.getenv("SOLACE_HOST")
VPN_NAME = os.getenv("SOLACE_VPN")

USERNAME = os.getenv("SOLACE_USERNAME")
PASSWORD = os.getenv("SOLACE_PASSWORD")

if not all([SOLACE_HOST, VPN_NAME, USERNAME, PASSWORD]):
    raise ValueError(
        "Set SOLACE_HOST, SOLACE_VPN, "
        "SOLACE_USERNAME and SOLACE_PASSWORD."
    )

SOLACE_HOST = SOLACE_HOST.rstrip("/")

BASE_URL = (
    f"{SOLACE_HOST}/SEMP/v2/config"
)

VPN_URL = (
    f"{BASE_URL}/msgVpns/{quote(VPN_NAME, safe='')}"
)

# =========================================================
# SESSION CONFIGURATION
# =========================================================

session = requests.Session()

session.auth = HTTPBasicAuth(
    USERNAME,
    PASSWORD
)

session.headers.update({
    "Content-Type": "application/json",
    "Accept": "application/json"
})

session.verify = False
session.timeout = 60


# =========================================================
# GENERIC SEMP REQUEST FUNCTION
# =========================================================

def semp_request(method, url, payload=None):

    response = session.request(
        method=method,
        url=url,
        json=payload,
        timeout=60
    )

    if response.status_code not in [
        200, 201, 202, 204
    ]:
        raise Exception(
            f"SEMP Error: {method} {url}\n"
            f"Status: {response.status_code}\n"
            f"Response: {response.text}"
        )

    return response


# =========================================================
# GENERIC OBJECT UPSERT
# =========================================================

def upsert_object(
    object_name,
    object_url,
    collection_url,
    payload,
    fallback_value=None
):

    print(f"\nProcessing {object_name}")

    check = session.get(
        object_url,
        timeout=60
    )

    # Object exists
    if check.status_code == 200:

        print(f"{object_name} already exists.")
        print("Updating object...")

        response = semp_request(
            "PATCH",
            object_url,
            payload
        )

        print(
            f"UPDATE SUCCESS: {response.status_code}"
        )

        return None

    # Object does not exist
    elif check.status_code == 404 or (
        check.status_code == 400
        and "NOT_FOUND" in check.text
    ):

        print(f"{object_name} does not exist.")
        print("Creating object...")

        response = session.post(
            collection_url,
            json=payload,
            timeout=60
        )

        # Handle authorization restriction
        if (
            fallback_value
            and response.status_code in [400, 401, 403]
            and (
                "UNAUTHORIZED" in response.text
                or "Authorization Access Level" in response.text
            )
        ):

            print(
                f"WARNING: Unable to create {object_name} "
                "due to insufficient SEMP permissions."
            )

            print(
                f"Using fallback: {fallback_value}"
            )

            return fallback_value

        if response.status_code not in [200, 201, 202, 204]:

            raise Exception(
                f"CREATE FAILED: {object_name}\n"
                f"Status: {response.status_code}\n"
                f"Response: {response.text}"
            )

        print(
            f"CREATE SUCCESS: {response.status_code}"
        )

        return None

    else:

        raise Exception(
            f"Unable to check {object_name}: "
            f"{check.status_code} - {check.text}"
        )

# =========================================================
# 1. CLIENT PROFILE
# =========================================================

def process_client_profiles(config):

    print(
        "\nSkipping Client Profile creation "
        "as requested."
    )

    return "default"

# =========================================================
# 2. QUEUES
# =========================================================

def process_queues(config):

    queues = config.get(
        "Queue", {}
    ).get("create", [])

    collection_url = (
        f"{VPN_URL}/queues"
    )

    for queue in queues:

        queue_data = queue.copy()

        queue_name = queue_data["queueName"]

        object_url = (
            f"{collection_url}/"
            f"{quote(queue_name, safe='')}"
        )

        upsert_object(
            f"Queue: {queue_name}",
            object_url,
            collection_url,
            queue_data
        )


# =========================================================
# 3. QUEUE TOPIC SUBSCRIPTIONS
# =========================================================

# =========================================================
# 3. QUEUE TOPIC SUBSCRIPTIONS
# =========================================================

def process_subscriptions(config):

    subscriptions = config.get(
        "Subscription", {}
    ).get("create", [])

    for item in subscriptions:

        queue_name = item["queueName"]

        topics = item.get(
            "SUBSCRIPTION_LIST", []
        )

        queue_path = (
            f"{VPN_URL}/queues/"
            f"{quote(queue_name, safe='')}"
        )

        collection_url = (
            f"{queue_path}/subscriptions"
        )

        for topic in topics:

            encoded_topic = quote(topic, safe='')

            payload = {
                "msgVpnName": VPN_NAME,
                "queueName": queue_name,
                "subscriptionTopic": topic
            }

            object_url = (
                f"{collection_url}/"
                f"{encoded_topic}"
            )

            print(
                f"\nProcessing Queue Subscription:"
            )

            print(f"Queue: {queue_name}")
            print(f"Topic: {topic}")

            check = session.get(
                object_url,
                timeout=60
            )

            # Subscription already exists
            if check.status_code == 200:

                print(
                    "Subscription already exists. Skipping."
                )

                continue

            # Subscription does not exist
            elif check.status_code == 404 or (
                check.status_code == 400
                and "NOT_FOUND" in check.text
            ):

                print(
                    "Subscription not found. Creating..."
                )

                response = session.post(
                    collection_url,
                    json=payload,
                    timeout=60
                )

                if response.status_code in [
                    200, 201, 202, 204
                ]:

                    print(
                        "SUBSCRIPTION CREATED:",
                        response.status_code
                    )

                else:

                    raise Exception(
                        f"Subscription creation failed: "
                        f"{response.status_code} "
                        f"{response.text}"
                    )

            else:

                raise Exception(
                    f"Subscription check failed: "
                    f"{check.status_code} "
                    f"{check.text}"
                )


# =========================================================
# 4. REST DELIVERY POINT
# =========================================================


# =========================================================
# 4. REST DELIVERY POINT
# =========================================================


# =========================================================
# 4. REST DELIVERY POINT
# =========================================================


def process_rdps(config):

    rdps = config.get(
        "RDP", {}
    ).get("create", [])

    collection_url = (
        f"{VPN_URL}/restDeliveryPoints"
    )

    for rdp in rdps:

        rdp_data = rdp.copy()

        rdp_data["clientProfileName"] = "default"
        rdp_data["enabled"] = True

        rdp_name = rdp_data[
            "restDeliveryPointName"
        ]

        object_url = (
            f"{collection_url}/"
            f"{quote(rdp_name, safe='')}"
        )

        print(
            f"\nCreating/Updating RDP: {rdp_name}"
        )

        upsert_object(
            f"RDP: {rdp_name}",
            object_url,
            collection_url,
            rdp_data
        )


# =========================================================
# 5. REST CONSUMER
# =========================================================


# =========================================================
# 5. REST CONSUMER
# =========================================================

def process_rest_consumers(config):

    consumers = config.get(
        "RestConsumer", {}
    ).get("create", [])

    # Read destination host from configuration file
    rdp_host = read_rdp_host()

    for consumer in consumers:

        consumer_data = consumer.copy()

        rdp_name = consumer_data["restDeliveryPointName"]

        consumer_name = consumer_data["restConsumerName"]

        # Set destination host dynamically
        consumer_data["remoteHost"] = rdp_host

        # Read OAuth credentials directly from JSON
        consumer_data["authenticationOauthClientId"] = (
            consumer["authenticationOauthClientId"]
        )

        consumer_data["authenticationOauthClientSecret"] = (
            consumer["authenticationOauthClientSecret"]
        )

        consumer_data["authenticationOauthClientTokenEndpoint"] = (
            consumer["authenticationOauthClientTokenEndpoint"]
        )

        collection_url = (
            f"{VPN_URL}/restDeliveryPoints/"
            f"{quote(rdp_name, safe='')}/restConsumers"
        )

        object_url = (
            f"{collection_url}/"
            f"{quote(consumer_name, safe='')}"
        )

        print(
            f"\nCreating/Updating REST Consumer: {consumer_name}"
        )

        print(f"RDP: {rdp_name}")
        print(f"Remote Host: {rdp_host}")

        upsert_object(
            f"REST Consumer: {consumer_name}",
            object_url,
            collection_url,
            consumer_data
        )

# =========================================================
# 6. RDP QUEUE BINDINGS
# =========================================================

def process_rdp_queue_bindings(config):

    bindings = config.get(
        "RDP_Queue_Binding", {}
    ).get("create", [])

    for binding in bindings:

        binding_data = binding.copy()

        rdp_name = binding_data[
            "restDeliveryPointName"
        ]

        queue_name = binding_data[
            "queueBindingName"
        ]

        collection_url = (
            f"{VPN_URL}/restDeliveryPoints/"
            f"{quote(rdp_name, safe='')}/queueBindings"
        )

        object_url = (
            f"{collection_url}/"
            f"{quote(queue_name, safe='')}"
        )

        upsert_object(
            f"RDP Queue Binding: {queue_name}",
            object_url,
            collection_url,
            binding_data
        )


# =========================================================
# READ RDP HOST CONFIGURATION
# =========================================================


# =========================================================
# READ RDP HOST CONFIGURATION
# =========================================================


from pathlib import Path
import json

def read_rdp_host():

    # Locate repository root
    repo_root = Path(__file__).resolve().parent.parent

    # Build absolute config file path
    config_file = repo_root / "config" / "rdpconfig.txt"

    print("\n========== RDP HOST CONFIGURATION ==========")
    print(f"Config file path: {config_file}")
    print(f"File exists: {config_file.exists()}")

    if not config_file.exists():
        raise FileNotFoundError(
            f"RDP configuration file not found: {config_file}"
        )

    # Read JSON configuration
    with open(config_file, "r", encoding="utf-8-sig") as file:
        config = json.load(file)

    host = str(config.get("host", "")).strip()

    if not host:
        raise ValueError(
            "Host value is missing or empty in rdpconfig.txt"
        )

    print(f"Successfully loaded RDP Host: {host}")
    print("============================================\n")

    return host


# =========================================================
# MAIN CONFIGURATION PROCESSING
# =========================================================

def main():

    config_file = (
        "script/solace_objects_modified.json"
    )

    with open(config_file, "r") as file:

        config = json.load(file)

    print("\n================================")
    print("SOLACE OBJECT CONFIGURATION")
    print("================================")

    # Dependency-based execution order.

    process_client_profiles(config)

    process_queues(config)

    process_subscriptions(config)

    process_rdps(config)

    process_rest_consumers(config)

    process_rdp_queue_bindings(config)

    print("\n================================")
    print("SOLACE CONFIGURATION COMPLETED")
    print("================================")


# =========================================================
# EXECUTION
# =========================================================

if __name__ == "__main__":

    try:

        main()

    except Exception as error:

        print("\nCONFIGURATION FAILED")
        print(str(error))
        raise
