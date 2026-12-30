
import os
import json
import logging
import re
from pathlib import Path
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


# ============================================================
# CONFIGURATION
# ============================================================

EP_BASE_URL = "https://api.solace.cloud/api/v2/architecture"

EP_TOKEN = os.getenv("SOLACE_EVENT_PORTAL_TOKEN")
SEMP_BASE_URL = os.getenv("SOLACE_SEMP_BASE_URL", "").rstrip("/")
SEMP_USERNAME = os.getenv("SOLACE_SEMP_USERNAME")
SEMP_PASSWORD = os.getenv("SOLACE_SEMP_PASSWORD")

APPLICATION_NAME = os.getenv("APPLICATION_NAME", "").strip()
MESSAGE_VPN = os.getenv("MESSAGE_VPN", "").strip()

OUTPUT_DIR = Path("output")
OUTPUT_FILE = OUTPUT_DIR / "solace_application_report.json"

PAGE_SIZE = 100
TIMEOUT = 30

# Set to true only when using a trusted internal CA
VERIFY_SSL = True


# ============================================================
# VALIDATION
# ============================================================

def validate_config():

    required = {
        "SOLACE_EVENT_PORTAL_TOKEN": EP_TOKEN,
        "SOLACE_SEMP_BASE_URL": SEMP_BASE_URL,
        "SOLACE_SEMP_USERNAME": SEMP_USERNAME,
        "SOLACE_SEMP_PASSWORD": SEMP_PASSWORD,
        "APPLICATION_NAME": APPLICATION_NAME,
        "MESSAGE_VPN": MESSAGE_VPN
    }

    missing = [
        key for key, value in required.items()
        if not value
    ]

    if missing:
        raise ValueError(
            "Missing configuration: " + ", ".join(missing)
        )

    if not SEMP_BASE_URL.startswith("https://"):
        raise ValueError(
            "SEMP_BASE_URL must use HTTPS"
        )


# ============================================================
# LOGGING
# ============================================================

OUTPUT_DIR.mkdir(exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(
            OUTPUT_DIR / "extraction.log",
            encoding="utf-8"
        )
    ]
)

logger = logging.getLogger("SolaceApplicationReader")


# ============================================================
# HTTP SESSION
# ============================================================

def create_session():

    session = requests.Session()

    retry = Retry(
        total=3,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"]
    )

    adapter = HTTPAdapter(max_retries=retry)

    session.mount("https://", adapter)

    return session


ep_session = create_session()

ep_session.headers.update({
    "Authorization": f"Bearer {EP_TOKEN}",
    "Accept": "application/json"
})

semp_session = create_session()

semp_session.auth = (
    SEMP_USERNAME,
    SEMP_PASSWORD
)

semp_session.headers.update({
    "Accept": "application/json"
})


# ============================================================
# GENERIC API GET
# ============================================================

def request_get(session, url, params=None):

    response = session.get(
        url,
        params=params,
        timeout=TIMEOUT,
        verify=VERIFY_SSL
    )

    response.raise_for_status()

    result = response.json()

    if isinstance(result, dict):
        return result.get("data", result)

    return result


# ============================================================
# EVENT PORTAL API
# ============================================================

def ep_get(endpoint, params=None):

    url = f"{EP_BASE_URL}/{endpoint}"

    return request_get(
        ep_session,
        url,
        params
    )


def ep_get_all(endpoint, extra_params=None):

    records = []
    page = 1

    while True:

        params = {
            "pageSize": PAGE_SIZE,
            "pageNumber": page
        }

        if extra_params:
            params.update(extra_params)

        data = ep_get(endpoint, params)

        if isinstance(data, dict):
            data = [data]

        if not isinstance(data, list) or not data:
            break

        records.extend(data)

        if len(data) < PAGE_SIZE:
            break

        page += 1

    return records


# ============================================================
# EVENT PORTAL APPLICATION LOOKUP
# ============================================================

def find_application():

    logger.info("Searching for application: %s",
                APPLICATION_NAME)

    applications = ep_get_all("applications")

    matches = [
        app for app in applications
        if app.get("name", "").casefold()
        == APPLICATION_NAME.casefold()
    ]

    if not matches:

        raise ValueError(
            f"Application not found: {APPLICATION_NAME}"
        )

    if len(matches) > 1:

        raise ValueError(
            "Multiple applications have the same name. "
            "Use an application ID to disambiguate."
        )

    return matches[0]


# ============================================================
# APPLICATION VERSION DETAILS
# ============================================================

def get_application_versions(application_id):

    return ep_get_all(
        "applicationVersions",
        {"applicationIds": application_id}
    )


# ============================================================
# EVENT DETAILS
# ============================================================

event_cache = {}


def get_event_name(event_version_id):

    if event_version_id in event_cache:
        return event_cache[event_version_id]

    try:

        version = ep_get(
            f"eventVersions/{quote(str(event_version_id), safe='')}"
        )

        event_id = version.get("eventId")

        if event_id:

            event = ep_get(
                f"events/{quote(str(event_id), safe='')}"
            )

            name = event.get("name", event_id)

        else:
            name = version.get("name", event_version_id)

        event_cache[event_version_id] = name

        return name

    except requests.RequestException as error:

        logger.warning(
            "Unable to resolve event %s: %s",
            event_version_id,
            error
        )

        return event_version_id


# ============================================================
# CONSUMER DETAILS
# ============================================================

def get_consumers(version_id):

    return ep_get_all(
        "consumers",
        {"applicationVersionIds": version_id}
    )


# ============================================================
# RECURSIVE CONFIGURATION EXTRACTION
# ============================================================

def collect_values(obj, target_keys):

    """
    Recursively find values associated with selected
    configuration keys in Event Portal records.
    """

    found = []

    if isinstance(obj, dict):

        for key, value in obj.items():

            if key.lower() in target_keys:

                if isinstance(value, str) and value.strip():
                    found.append(value.strip())

                elif isinstance(value, list):

                    found.extend(
                        str(item).strip()
                        for item in value
                        if isinstance(item, str) and item.strip()
                    )

            if isinstance(value, (dict, list)):
                found.extend(
                    collect_values(value, target_keys)
                )

    elif isinstance(obj, list):

        for item in obj:

            found.extend(
                collect_values(item, target_keys)
            )

    return list(dict.fromkeys(found))


# ============================================================
# SEMP API
# ============================================================

def semp_get(endpoint):

    url = (
        f"{SEMP_BASE_URL}/SEMP/v2/config/"
        f"msgVpns/{quote(MESSAGE_VPN, safe='')}/"
        f"{endpoint}"
    )

    return request_get(
        semp_session,
        url
    )


def semp_get_all(endpoint):

    data = semp_get(endpoint)

    if isinstance(data, list):
        return data

    if isinstance(data, dict):
        return [data]

    return []


# ============================================================
# QUEUE CONFIGURATION
# ============================================================

def get_queue_details(queue_name):

    logger.info("Reading queue: %s", queue_name)

    encoded_name = quote(queue_name, safe="")

    try:

        queue = semp_get(
            f"queues/{encoded_name}"
        )

        subscriptions = semp_get_all(
            f"queues/{encoded_name}/subscriptions"
        )

        return {
            "queue_name": queue_name,
            "configuration": queue,
            "subscriptions": subscriptions,
            "status": "retrieved"
        }

    except requests.RequestException as error:

        logger.warning(
            "Queue retrieval failed: %s : %s",
            queue_name,
            error
        )

        return {
            "queue_name": queue_name,
            "status": "unavailable",
            "error": str(error)
        }


# ============================================================
# CLIENT PROFILE CONFIGURATION
# ============================================================

def get_client_profiles(profile_names):

    logger.info("Reading Client Profiles")

    try:

        profiles = semp_get_all("clientProfiles")

        if not profile_names:

            return {
                "status": "no_profile_reference_found",
                "profiles": []
            }

        selected = [
            profile for profile in profiles
            if profile.get("clientProfileName") in profile_names
        ]

        return {
            "status": "retrieved",
            "requested_names": profile_names,
            "profiles": selected,
            "not_found": [
                name for name in profile_names
                if name not in {
                    p.get("clientProfileName")
                    for p in selected
                }
            ]
        }

    except requests.RequestException as error:

        logger.error("Client Profile retrieval failed: %s",
                     error)

        return {
            "status": "unavailable",
            "error": str(error)
        }


# ============================================================
# RDP CONFIGURATION
# ============================================================

def get_rdp_details(application_queue_names):

    logger.info("Reading REST Delivery Points")

    try:

        rdps = semp_get_all("restDeliveryPoints")

        results = []

        for rdp in rdps:

            rdp_name = rdp.get("restDeliveryPointName")

            if not rdp_name:
                continue

            encoded_rdp = quote(rdp_name, safe="")

            try:

                bindings = semp_get_all(
                    f"restDeliveryPoints/{encoded_rdp}/queueBindings"
                )

                consumers = semp_get_all(
                    f"restDeliveryPoints/{encoded_rdp}/restConsumers"
                )

                binding_queue_names = {
                    binding.get("queueBindingName")
                    for binding in bindings
                    if binding.get("queueBindingName")
                }

                matched_queues = sorted(
                    binding_queue_names.intersection(
                        application_queue_names
                    )
                )

                # Include only RDPs connected to a queue
                # identified in the Event Portal application.
                if not matched_queues:
                    continue

                results.append({

                    "rdp_name": rdp_name,

                    "rdp_configuration": rdp,

                    "queue_bindings": bindings,

                    "rest_consumers": consumers,

                    "matched_application_queues": matched_queues,

                    "association_status": "matched_by_queue_name"

                })

            except requests.RequestException as error:

                results.append({

                    "rdp_name": rdp_name,

                    "status": "partial",

                    "error": str(error)

                })

        return {
            "status": "retrieved",
            "rdps": results
        }

    except requests.RequestException as error:

        logger.error("RDP retrieval failed: %s", error)

        return {
            "status": "unavailable",
            "error": str(error)
        }


# ============================================================
# MAIN EXTRACTION
# ============================================================

def main():

    validate_config()

    logger.info("Starting application extraction")

    # --------------------------------------------------------
    # 1. Find Application
    # --------------------------------------------------------

    application = find_application()

    application_id = application.get("id")

    domain_id = application.get("applicationDomainId")

    logger.info("Application ID: %s", application_id)

    # --------------------------------------------------------
    # 2. Application Domain
    # --------------------------------------------------------

    domains = ep_get_all("applicationDomains")

    domain = next(
        (
            item for item in domains
            if item.get("id") == domain_id
        ),
        {}
    )

    # --------------------------------------------------------
    # 3. Application Versions
    # --------------------------------------------------------

    versions = get_application_versions(application_id)

    application_version_reports = []

    all_consumers = []

    all_produced_events = []
    all_consumed_events = []

    for version in versions:

        version_id = version.get("id")

        produced_ids = version.get(
            "declaredProducedEventVersionIds", []
        )

        consumed_ids = version.get(
            "declaredConsumedEventVersionIds", []
        )

        produced_events = [
            {
                "event_version_id": event_id,
                "event_name": get_event_name(event_id)
            }
            for event_id in produced_ids
        ]

        consumed_events = [
            {
                "event_version_id": event_id,
                "event_name": get_event_name(event_id)
            }
            for event_id in consumed_ids
        ]

        consumers = get_consumers(version_id)

        all_consumers.extend(consumers)

        all_produced_events.extend(produced_events)
        all_consumed_events.extend(consumed_events)

        application_version_reports.append({

            "version_id": version_id,

            "version": version.get("version"),

            "raw_event_portal_record": version,

            "published_events": produced_events,

            "consumed_events": consumed_events,

            "consumers": consumers

        })

    # --------------------------------------------------------
    # 4. Discover Broker Object References
    # --------------------------------------------------------

    application_records = [
        application,
        *versions,
        *all_consumers
    ]

    queue_names = collect_values(
        application_records,
        {
            "queuename",
            "queuebindingname"
        }
    )

    profile_names = collect_values(
        application_records,
        {
            "clientprofilename"
        }
    )

    # Queue/consumer name can be a queue reference in
    # some Event Portal consumer models. Keep it separately
    # rather than treating every consumer as a broker queue.
    consumer_names = collect_values(
        all_consumers,
        {
            "consumername"
        }
    )

    # --------------------------------------------------------
    # 5. Read Queue Configurations
    # --------------------------------------------------------

    queue_reports = [
        get_queue_details(name)
        for name in queue_names
    ]

    # --------------------------------------------------------
    # 6. Read Client Profiles
    # --------------------------------------------------------

    client_profiles = get_client_profiles(profile_names)

    # --------------------------------------------------------
    # 7. Read RDP / Bindings / REST Consumers
    # --------------------------------------------------------

    rdp_report = get_rdp_details(
        set(queue_names)
    )

    # --------------------------------------------------------
    # 8. Final Report
    # --------------------------------------------------------

    report = {

        "report_information": {

            "application_name": APPLICATION_NAME,

            "application_id": application_id,

            "message_vpn": MESSAGE_VPN,

            "extraction_status": "completed",

            "report_version": "1.0"

        },

        "event_portal": {

            "application": application,

            "application_domain": domain,

            "application_versions": application_version_reports,

            "published_events": all_produced_events,

            "consumed_events": all_consumed_events,

            "consumers": all_consumers

        },

        "broker_configuration": {

            "queue_names_discovered": queue_names,

            "consumer_names_discovered": consumer_names,

            "queues": queue_reports,

            "client_profiles": client_profiles,

            "rest_delivery_points": rdp_report

        },

        "extraction_notes": [

            "Event Portal records are retained as returned by the API.",

            "Broker configuration is retrieved from SEMP v2.",

            "Broker objects are associated with the application using discovered queue names.",

            "Objects without a reliable application association are not represented as confirmed application objects.",

            "An empty result does not necessarily mean that an object does not exist."

        ]

    }

    OUTPUT_DIR.mkdir(exist_ok=True)

    with open(
        OUTPUT_FILE,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            report,
            file,
            indent=4,
            ensure_ascii=False,
            default=str
        )

    logger.info("Extraction completed successfully")

    logger.info("Report: %s", OUTPUT_FILE)

    logger.info("Versions: %s", len(versions))

    logger.info("Consumers: %s", len(all_consumers))

    logger.info("Queues discovered: %s", len(queue_names))

    logger.info(
        "RDPs matched: %s",
        len(rdp_report.get("rdps", []))
    )


# ============================================================
# EXECUTION
# ============================================================

if __name__ == "__main__":

    try:

        main()

    except requests.HTTPError as error:

        logger.exception("HTTP API error: %s", error)

        raise

    except requests.RequestException as error:

        logger.exception("Connection error: %s", error)

        raise

    except Exception as error:

        logger.exception("Extraction failed: %s", error)

        raise
