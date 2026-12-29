import os
import json
import requests
import urllib3
from requests.auth import HTTPBasicAuth

# Disable SSL warnings (for testing only)
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# =========================================================
# Solace Connection Details
# =========================================================
# SOLACE_HOST = os.getenv(
# "SOLACE_HOST",
# "https://mr-connection-gd5ebbeax94.messaging.solace.cloud:943"
# )

# SOLACE_HOST = os.getenv(
#    "SOLACE_HOST",
#    "https://marsglbdev04.messaging.effem.com:943/SEMP/v2/config"
# )

SOLACE_HOST = os.getenv("SOLACE_HOST")

# VPN_NAME = os.getenv("SOLACE_VPN", "marssb-saz-use2-glb04")

VPN_NAME = os.getenv("SOLACE_VPN")

USERNAME = os.getenv("SOLACE_USERNAME")
PASSWORD = os.getenv("SOLACE_PASSWORD")

# =========================================================
# Validate Credentials
# =========================================================
if not USERNAME or not PASSWORD:
    raise ValueError(
        "SOLACE_USERNAME and SOLACE_PASSWORD must be set."
    )

# =========================================================
# Session Configuration
# =========================================================
session = requests.Session()

session.auth = HTTPBasicAuth(USERNAME, PASSWORD)

session.headers.update({
    "Content-Type": "application/json"
})

session.verify = False

# =========================================================
# Read JSON Configuration
# =========================================================
with open("script/solace_objects.json", "r") as f:
    config = json.load(f)

# url = f"{SOLACE_HOST}/SEMP/v2/config/msgVpns"

# response = session.get(url)

# print(response.status_code)
# print(response.text)

# =========================================================
# Function: Check Queue Exists
# =========================================================
def queue_exists(queue_name):
#    url = (
#        f"{SOLACE_HOST}/SEMP/v2/config/"
#        f"msgVpns/{VPN_NAME}/queues/{queue_name}"
#    )

    url = (
        f"{SOLACE_HOST}/SEMP/v2/config/"
        f"msgVpns/{VPN_NAME}/queues/{queue_name}"
    )

    response = session.get(url)

    if response.status_code == 200:
        return True

    if response.status_code == 404:
        return False

    print(
        f"Error checking queue {queue_name}: "
        f"{response.status_code} - {response.text}"
    )

    return False

# =========================================================
# Function: Create Queue
# =========================================================
def create_queue(queue_data):
    url = (
        f"{SOLACE_HOST}/SEMP/v2/config/"
        f"msgVpns/{VPN_NAME}/queues"
    )

    return session.post(
        url,
        json=queue_data
    )

# =========================================================
# Function: Update Queue
# =========================================================
def update_queue(queue_name, queue_data):
    url = (
        f"{SOLACE_HOST}/SEMP/v2/config/"
        f"msgVpns/{VPN_NAME}/queues/{queue_name}"
    )

    return session.patch(
        url,
        json=queue_data
    )

# =========================================================
# Process Queues
# =========================================================
for queue in config.get("queues", []):

    queue_name = queue["queueName"]

    try:

        if queue_exists(queue_name):

            print(f"\nQueue '{queue_name}' already exists.")
            print("Updating queue...")

            response = update_queue(
                queue_name,
                queue
            )

            print(
                f"UPDATE Status: {response.status_code}"
            )

            print(response.text)

        else:

            print(
                f"\nCreating queue '{queue_name}'..."
            )

            response = create_queue(queue)

            print(
                f"CREATE Status: {response.status_code}"
            )

            print(response.text)

    except Exception as e:

        print(
            f"Error processing queue "
            f"'{queue_name}': {str(e)}"
        )

print("\nQueue processing completed.")


# =========================================================
# Solace Event Portal Configuration
# =========================================================

EP_BASE_URL = "https://api.solace.cloud/api/v2/architecture"

EP_TOKEN = os.getenv("SOLACE_EVENT_PORTAL_TOKEN")
APP_NAME = "azure-datalake-storage-amer"

if not EP_TOKEN:
    raise ValueError(
        "SOLACE_EVENT_PORTAL_TOKEN must be set."
    )

ep_session = requests.Session()

ep_session.headers.update({
    "Authorization": f"Bearer {EP_TOKEN}",
    "Accept": "application/json"
})


def ep_get(endpoint, params=None):

    url = f"{EP_BASE_URL}/{endpoint}"

    response = ep_session.get(
        url,
        params=params,
        timeout=60
    )

    response.raise_for_status()

    return response.json()


# =========================================================
# Find Design Application TestApp
# =========================================================

def get_design_application():

    result = ep_get(
        "applications",
        {
            "name": APP_NAME,
            "pageSize": 100,
            "pageNumber": 1
        }
    )

    applications = result.get("data", [])

    if isinstance(applications, dict):
        applications = [applications]

    matches = [
        app for app in applications
        if app.get("name") == APP_NAME
    ]

    if not matches:
        raise Exception(
            f"Application '{APP_NAME}' not found."
        )

    if len(matches) > 1:
        raise Exception(
            f"Multiple applications named '{APP_NAME}'. "
            "Specify the Application Domain."
        )

    return matches[0]


# =========================================================
# Retrieve Application Version Details
# =========================================================

def get_application_version(version_id):

    return ep_get(
        f"applicationVersions/{version_id}"
    )


# =========================================================
# Retrieve Queue Configuration
# =========================================================

def get_queue_configuration(queue_config_id):

    return ep_get(
        f"designer/configuration/solaceQueues/"
        f"{queue_config_id}"
    )


# =========================================================
# Main Event Portal Retrieval
# =========================================================

application = get_design_application()

print("\nApplication Found:")
print(application.get("name"))
print("Application ID:", application.get("id"))

# Save the raw application response for inspection.
os.makedirs("config", exist_ok=True)

with open(
    "config/TestApp_application_debug.json",
    "w"
) as f:
    json.dump(application, f, indent=4)

print("\nApplication metadata saved.")

# Inspect application metadata to identify version IDs.
print("\nApplication metadata:")
print(json.dumps(application, indent=4))
