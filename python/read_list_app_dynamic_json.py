import argparse
import json
import os
import sys
from typing import Any, Dict, Iterable, List, Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


# =========================================================
# Solace Event Portal Configuration
# =========================================================

BASE_URL = os.getenv(
    "SOLACE_EVENT_PORTAL_BASE_URL",
    "https://api.solace.cloud/api/v2/architecture",
).rstrip("/")

TOKEN = os.getenv("SOLACE_EVENT_PORTAL_TOKEN")

PAGE_SIZE = 100
REQUEST_TIMEOUT = 30

if not TOKEN:
    raise ValueError("SOLACE_EVENT_PORTAL_TOKEN is missing")


# =========================================================
# HTTP session
# =========================================================

session = requests.Session()

session.headers.update(
    {
        "Authorization": f"Bearer {TOKEN}",
        "Accept": "application/json",
        "User-Agent": "solace-event-portal-report/2.0",
    }
)

retry_policy = Retry(
    total=4,
    connect=4,
    read=4,
    status=4,
    backoff_factor=1,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset({"GET"}),
    respect_retry_after_header=True,
)

adapter = HTTPAdapter(max_retries=retry_policy)
session.mount("https://", adapter)
session.mount("http://", adapter)


# =========================================================
# API helpers
# =========================================================

def api_get(
    endpoint: str,
    params: Optional[Dict[str, Any]] = None,
) -> Any:
    """Perform a GET request and return the API's data property."""

    url = f"{BASE_URL}/{endpoint.lstrip('/')}"

    response = session.get(
        url,
        params=params,
        timeout=REQUEST_TIMEOUT,
    )

    try:
        response.raise_for_status()
    except requests.HTTPError as error:
        detail = response.text.strip()

        if len(detail) > 1000:
            detail = detail[:1000] + "...[truncated]"

        raise requests.HTTPError(
            f"{error}; URL={response.url}; response={detail!r}",
            response=response,
        ) from error

    try:
        result = response.json()
    except requests.JSONDecodeError as error:
        raise ValueError(
            f"Solace returned a non-JSON response for {response.url}"
        ) from error

    if isinstance(result, dict):
        return result.get("data", result)

    return result


def normalize_filter_value(value: Any) -> Any:
    """
    Convert list-like filter values to comma-separated strings.

    Solace describes filters such as entityIds and applicationIds as arrays
    separated by commas.
    """

    if isinstance(value, (list, tuple, set)):
        return ",".join(str(item) for item in value)

    return value


def get_all(
    endpoint: str,
    extra_params: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Read every page from a paginated collection endpoint."""

    records: List[Dict[str, Any]] = []
    page_number = 1

    normalized_extra_params = {
        key: normalize_filter_value(value)
        for key, value in (extra_params or {}).items()
        if value is not None
    }

    while True:
        params = {
            "pageSize": PAGE_SIZE,
            "pageNumber": page_number,
            **normalized_extra_params,
        }

        data = api_get(endpoint, params)

        if not isinstance(data, list):
            raise TypeError(
                f"Expected a list from {endpoint}, "
                f"but received {type(data).__name__}"
            )

        if not data:
            break

        records.extend(data)

        if len(data) < PAGE_SIZE:
            break

        page_number += 1

    return records

# =========================================================
# Application Name Input
# =========================================================

def get_application_name() -> str:
    """
    Read application name supplied through GitHub Actions.
    """

    application_name = os.getenv(
        "APPLICATION_NAME",
        ""
    ).strip()

    if not application_name:
        raise ValueError(
            "Application Name is missing. "
            "Please provide it through GitHub Actions."
        )

    return application_name


# =========================================================
# General formatting
# =========================================================

def display_value(value: Any) -> str:
    if value is None:
        return "Not specified"

    if isinstance(value, bool):
        return "true" if value else "false"

    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)

    return str(value)


def print_nested(value: Any, indent: int = 4) -> None:
    """Print an arbitrary JSON-compatible structure recursively."""

    prefix = " " * indent

    if isinstance(value, dict):
        if not value:
            print(f"{prefix}{{}}")
            return

        for key, nested_value in value.items():
            if isinstance(nested_value, (dict, list)):
                print(f"{prefix}{key}:")

                print_nested(
                    nested_value,
                    indent + 2,
                )
            else:
                print(
                    f"{prefix}{key}: "
                    f"{display_value(nested_value)}"
                )

        return

    if isinstance(value, list):
        if not value:
            print(f"{prefix}[]")
            return

        for index, item in enumerate(value, start=1):
            if isinstance(item, (dict, list)):
                print(f"{prefix}- Item {index}:")

                print_nested(
                    item,
                    indent + 2,
                )
            else:
                print(f"{prefix}- {display_value(item)}")

        return

    print(f"{prefix}{display_value(value)}")


def first_present(
    record: Dict[str, Any],
    keys: Iterable[str],
    default: Any = None,
) -> Any:
    for key in keys:
        value = record.get(key)

        if value not in (None, "", [], {}):
            return value

    return default


# =========================================================
# Event lookup
# =========================================================

event_cache: Dict[str, str] = {}


def get_event_name(event_version_id: str) -> str:
    if event_version_id in event_cache:
        return event_cache[event_version_id]

    try:
        version = api_get(
            f"eventVersions/{event_version_id}"
        )

        if not isinstance(version, dict):
            return event_version_id

        event_id = version.get("eventId")

        if event_id:
            event = api_get(f"events/{event_id}")

            if isinstance(event, dict):
                event_name = event.get("name", event_id)
            else:
                event_name = event_id
        else:
            event_name = version.get(
                "name",
                event_version_id,
            )

        event_cache[event_version_id] = str(event_name)

        return str(event_name)

    except requests.RequestException as error:
        print(
            f"  - Warning: could not resolve event "
            f"{event_version_id}: {error}"
        )

        return event_version_id


# =========================================================
# Subscription extraction
# =========================================================

def subscription_value(subscription: Any) -> str:
    if isinstance(subscription, str):
        return subscription

    if isinstance(subscription, dict):
        for key in (
            "topic",
            "topicName",
            "subscription",
            "name",
        ):
            value = subscription.get(key)

            if value:
                return str(value)

        address = subscription.get("address")

        if isinstance(address, dict):
            levels = address.get("addressLevels", [])

            if levels:
                names = [
                    str(level.get("name", ""))
                    for level in levels
                    if isinstance(level, dict)
                    and level.get("name")
                ]

                if names:
                    return "/".join(names)

        if isinstance(address, str):
            return address

        return json.dumps(
            subscription,
            ensure_ascii=False,
            sort_keys=True,
        )

    return str(subscription)


# =========================================================
# RDP configuration
# =========================================================

RDP_ENDPOINT = (
    "designer/configuration/solaceRestDeliveryPoints"
)

QUEUE_BINDING_ENDPOINT = (
    "designer/configuration/"
    "solaceRestDeliveryPointQueueBindings"
)

CLIENT_PROFILE_NAME_ENDPOINT = (
    "designer/configuration/solaceClientProfileNames"
)



def get_rdp_configurations(
    application_version_id: str,
) -> List[Dict[str, Any]]:
    """
    Get RDP runtime configurations belonging to an application version.

    The API defines entityIds as designer entity identifiers. For this
    endpoint, the application version ID is used to retrieve configurations
    for that version.
    """

    return get_all(
        RDP_ENDPOINT,
        {"entityIds": application_version_id},
    )



def print_rdp_configuration(
    configuration: Dict[str, Any],
    position: int,
) -> None:
    """
    Print an RDP configuration without assuming a fixed schema.

    This is deliberate because the endpoint is beta and RDP settings vary
    by destination type.
    """

     def get_client_profile_name_configurations(
    application_version_id: str,
) -> List[Dict[str, Any]]:
    """
    Retrieve Client Profile Name configurations associated
    with an application version.
    """

    return get_all(
        CLIENT_PROFILE_NAME_ENDPOINT,
        {"entityIds": application_version_id},
    )

    rdp_name = first_present(
        configuration,
        (
            "name",
            "rdpName",
            "restDeliveryPointName",
            "displayName",
        ),
        default=f"RDP configuration {position}",
    )

    destination_type = first_present(
        configuration,
        (
            "destinationType",
            "rdpDestinationType",
            "type",
        ),
        default="Not specified",
    )

    event_broker_id = first_present(
        configuration,
        (
            "eventBrokerId",
            "messagingServiceId",
        ),
        default="Not specified",
    )

    client_profile = first_present(
        configuration,
        (
            "clientProfileName",
            "clientProfile",
        ),
        default="Not specified",
    )

    print(f"\n  RDP Name              : {rdp_name}")
    print(f"  Destination Type      : {display_value(destination_type)}")
    print(f"  Event Broker ID       : {display_value(event_broker_id)}")
    print(f"  Client Profile        : {display_value(client_profile)}")

  def build_client_profile(
    rdp_configurations: List[Dict[str, Any]],
    profile_name_configurations: List[Dict[str, Any]],
) -> Dict[str, Any]:

    profile_names = set()

    # -----------------------------------------------------
    # First: Extract from Client Profile Name configurations
    # -----------------------------------------------------

    for configuration in profile_name_configurations:

        value = configuration.get("value", {})

        if isinstance(value, str):
            profile_name = value

        elif isinstance(value, dict):
            profile_name = get_value(
                value,
                (
                    "clientProfileName",
                    "profileName",
                    "clientProfile",
                    "name",
                )
            )

        else:
            profile_name = None

        # Also check direct fields in the API response.
        if not profile_name:
            profile_name = get_value(
                configuration,
                (
                    "clientProfileName",
                    "profileName",
                    "clientProfile",
                )
            )

        if isinstance(profile_name, dict):
            profile_name = get_value(
                profile_name,
                ("name",)
            )

        if profile_name:
            profile_names.add(str(profile_name).strip())

    # -----------------------------------------------------
    # Second: Fallback to RDP configurations
    # -----------------------------------------------------

    if not profile_names:

        for configuration in rdp_configurations:

            profile_name = get_value(
                configuration,
                (
                    "clientProfileName",
                    "clientProfile",
                )
            )

            if isinstance(profile_name, dict):
                profile_name = get_value(
                    profile_name,
                    ("name",)
                )

            if profile_name:
                profile_names.add(str(profile_name).strip())

    # -----------------------------------------------------
    # Generate deployment object
    # -----------------------------------------------------

    if len(profile_names) == 1:
        return {
            "Create": {
                "name": next(iter(profile_names))
            }
        }

    if len(profile_names) > 1:
        print(
            "WARNING: Multiple Client Profile Names found:",
            sorted(profile_names)
        )

    return {
        "Create": {}
    } 

    # Print common nested sections first when they are present.
    common_sections = (
        "queueBindings",
        "restConsumers",
        "queueConfiguration",
        "connectionDetails",
        "authentication",
        "requestHeaders",
    )

    printed_sections = set()

    for section_name in common_sections:
        section = configuration.get(section_name)

        if section not in (None, "", [], {}):
            readable_name = (
                section_name
                .replace("Configuration", " Configuration")
                .replace("connectionDetails", "Connection Details")
                .replace("queueBindings", "Queue Bindings")
                .replace("restConsumers", "REST Consumers")
                .replace("authentication", "Authentication")
                .replace("requestHeaders", "Request Headers")
            )

            print(f"\n  {readable_name}:")

            print_nested(
                section,
                indent=4,
            )

            printed_sections.add(section_name)

    # Preserve every property returned by the beta API, including new or
    # destination-specific fields not yet known to this script.
    remaining_fields = {
        key: value
        for key, value in configuration.items()
        if key not in printed_sections
    }

    print("\n  Complete RDP Configuration:")

    print_nested(
        remaining_fields,
        indent=4,
    )

    print("\n  Raw RDP JSON:")

    raw_json = json.dumps(
        configuration,
        indent=4,
        ensure_ascii=False,
        sort_keys=True,
    )

    for line in raw_json.splitlines():
        print(f"    {line}")
# =========================================================
# Queue Binding Configuration
# =========================================================

def get_queue_binding_configurations(
    consumer_id: str,
) -> List[Dict[str, Any]]:
    """
    Retrieve RDP Queue Binding configurations
    associated with a consumer in an application.
    """

    return get_all(
        QUEUE_BINDING_ENDPOINT,
        {"entityIds": consumer_id},
    )


def print_queue_binding_configurations(
    consumer_id: str,
) -> None:

    print("\n  Queue Binding Configuration:")

    try:
        configurations = get_queue_binding_configurations(
            consumer_id
        )

    except requests.HTTPError as error:

        status_code = (
            error.response.status_code
            if error.response is not None
            else None
        )

        print(
            f"    Unable to read Queue Binding configuration: "
            f"{error}"
        )

        if status_code == 403:
            print(
                "    Check event_designer:access permission."
            )

        return

    if not configurations:
        print("    No Queue Binding configurations found.")
        return

    for position, configuration in enumerate(
        configurations,
        start=1,
    ):

        print(
            f"\n    Queue Binding {position}:"
        )

        if not isinstance(configuration, dict):
            print_nested(configuration, indent=8)
            continue

        # Print all returned configuration properties.
        print_nested(
            configuration,
            indent=8,
        )

        print("\n    Raw Queue Binding JSON:")

        raw_json = json.dumps(
            configuration,
            indent=4,
            ensure_ascii=False,
            sort_keys=True,
        )

        for line in raw_json.splitlines():
            print(f"      {line}")

# =========================================================
# Report functions
# =========================================================

def print_events(
    title: str,
    event_version_ids: Any,
) -> None:
    print(f"\n{title}:")

    if not isinstance(event_version_ids, list):
        print("  No events")
        return

    if not event_version_ids:
        print("  No events")
        return

    for event_version_id in event_version_ids:
        print(
            "  -",
            get_event_name(str(event_version_id)),
        )


def print_consumers(
    application_version_id: str,
) -> None:

    consumers = get_all(
        "consumers",
        {
            "applicationVersionIds":
                application_version_id
        },
    )

    print("\nQueue / Consumer Details:")

    if not consumers:
        print("  No consumers found")
        return

    for consumer in consumers:

        consumer_id = consumer.get("id")

        consumer_name = consumer.get(
            "name",
            "Unknown",
        )

        consumer_type = consumer.get(
            "consumerType",
            "Unknown",
        )

        print("\n" + "=" * 90)

        print(
            "\n  Queue / Consumer Name :",
            consumer_name,
        )

        print(
            "  Consumer ID           :",
            consumer_id or "Not available",
        )

        print(
            "  Consumer Type         :",
            consumer_type,
        )

        # ---------------------------------------------
        # Queue Subscriptions
        # ---------------------------------------------

        subscriptions = consumer.get(
            "subscriptions",
            [],
        )

        print("\n  Queue Subscriptions:")

        if subscriptions:
            for subscription in subscriptions:
                print(
                    "    -",
                    subscription_value(subscription),
                )
        else:
            print("    No subscriptions found")

        # ---------------------------------------------
        # Queue Binding Configuration
        # ---------------------------------------------

        if consumer_id:
            print_queue_binding_configurations(
                str(consumer_id)
            )
        else:
            print(
                "\n  Queue Binding Configuration:"
            )
            print(
                "    Consumer ID unavailable; "
                "cannot retrieve configuration."
            )


def print_rdp_configurations(
    application_version_id: str,
) -> None:
    print("\nRDP Runtime Configuration:")

    try:
        configurations = get_rdp_configurations(
            application_version_id
        )
    except requests.HTTPError as error:
        status_code = (
            error.response.status_code
            if error.response is not None
            else None
        )

        if status_code in (403, 404):
            print(
                "  RDP configuration could not be read. "
                "Verify that the token has "
                "'event_designer:access' and that this "
                "Event Portal tenant supports the beta RDP "
                "configuration endpoint."
            )
        else:
            print(f"  Unable to read RDP configuration: {error}")

        return

    if not configurations:
        print(
            "  No RDP configurations found for this "
            "application version"
        )
        return

    for position, configuration in enumerate(
        configurations,
        start=1,
    ):
        if not isinstance(configuration, dict):
            print(
                f"\n  RDP configuration {position}: "
                f"{display_value(configuration)}"
            )
            continue

        print_rdp_configuration(
            configuration,
            position,
        )

# =========================================================
# Deployment JSON Generation
# =========================================================

import re


# OUTPUT_FOLDER = "script"

OUTPUT_FOLDER = "scripts"
OUTPUT_FILENAME = "test_script.json"


def get_value(
    record: Dict[str, Any],
    aliases: Iterable[str],
) -> Any:
    """
    Return the first available value from a list of API field names.
    """

    if not isinstance(record, dict):
        return None

    for key in aliases:
        value = record.get(key)

        if value not in (None, "", [], {}):
            return value

    return None


def get_records(value: Any) -> List[Dict[str, Any]]:
    """
    Normalize an API property into a list of dictionaries.
    """

    if isinstance(value, dict):
        return [value]

    if isinstance(value, list):
        return [
            item for item in value
            if isinstance(item, dict)
        ]

    return []


def map_available_fields(
    source: Dict[str, Any],
    field_mapping: Dict[str, Iterable[str]],
) -> Dict[str, Any]:
    """
    Map only properties actually returned by Solace.
    """

    result = {}

    for target_field, source_aliases in field_mapping.items():

        value = get_value(
            source,
            source_aliases
        )

        if value is not None:
            result[target_field] = value

    return result


# ---------------------------------------------------------
# Queue mapping
# ---------------------------------------------------------

def build_queue_object(
    consumer: Dict[str, Any],
) -> Dict[str, Any]:

    field_mapping = {
        "queueName": (
            "queueName",
            "name",
        ),
        "owner": (
            "owner",
            "ownerName",
        ),
        "permission": (
            "permission",
        ),
        "egressEnabled": (
            "egressEnabled",
        ),
        "accessType": (
            "accessType",
        ),
        "maxRedeliveryCount": (
            "maxRedeliveryCount",
        ),
        "deadMsgQueue": (
            "deadMsgQueue",
            "deadMessageQueue",
        ),
    }

    return map_available_fields(
        consumer,
        field_mapping
    )


# ---------------------------------------------------------
# Subscription mapping
# ---------------------------------------------------------

def build_subscription_object(
    consumer: Dict[str, Any],
) -> Optional[Dict[str, Any]]:

    queue_name = get_value(
        consumer,
        (
            "queueName",
            "name",
        )
    )

    subscriptions = consumer.get(
        "subscriptions",
        []
    )

    if not queue_name or not isinstance(subscriptions, list):
        return None

    subscription_list = []

    for subscription in subscriptions:

        topic = subscription_value(subscription)

        if topic:
            subscription_list.append(topic)

    if not subscription_list:
        return None

    return {
        "queueName": queue_name,
        "SUBSCRIPTION_LIST": list(dict.fromkeys(subscription_list))
    }


# ---------------------------------------------------------
# Client Profile mapping
# ---------------------------------------------------------

def build_client_profile(
    rdp_configurations: List[Dict[str, Any]],
) -> Dict[str, Any]:

    profile_names = set()

    for configuration in rdp_configurations:

        profile_name = get_value(
            configuration,
            (
                "clientProfileName",
                "clientProfile",
            )
        )

        if isinstance(profile_name, dict):
            profile_name = get_value(
                profile_name,
                ("name",)
            )

        if profile_name:
            profile_names.add(str(profile_name))

    # The standard template supports one ClientProfile.Create object.
    # Do not arbitrarily select one when multiple profiles are found.

    if len(profile_names) == 1:

        return {
            "Create": {
                "name": next(iter(profile_names))
            }
        }

    return {
        "Create": {}
    }


# ---------------------------------------------------------
# RDP mapping
# ---------------------------------------------------------

def build_rdp_object(
    configuration: Dict[str, Any],
) -> Dict[str, Any]:

    field_mapping = {
        "clientProfileName": (
            "clientProfileName",
        ),
        "enabled": (
            "enabled",
        ),
        "restDeliveryPointName": (
            "restDeliveryPointName",
            "rdpName",
            "name",
        ),
        "service": (
            "service",
        ),
        "vendor": (
            "vendor",
        ),
    }

    return map_available_fields(
        configuration,
        field_mapping
    )


# ---------------------------------------------------------
# REST Consumer mapping
# ---------------------------------------------------------

def build_rest_consumer_object(
    consumer: Dict[str, Any],
    parent_rdp_name: Optional[str] = None,
) -> Dict[str, Any]:

    field_mapping = {
        "restDeliveryPointName": (
            "restDeliveryPointName",
        ),
        "restConsumerName": (
            "restConsumerName",
            "name",
        ),
        "remoteHost": (
            "remoteHost",
            "host",
        ),
        "remotePort": (
            "remotePort",
            "port",
        ),
        "httpMethod": (
            "httpMethod",
        ),
        "tlsEnabled": (
            "tlsEnabled",
        ),
        "outgoingConnectionCount": (
            "outgoingConnectionCount",
        ),
        "authenticationScheme": (
            "authenticationScheme",
        ),
        "authenticationOauthClientId": (
            "authenticationOauthClientId",
        ),
        "authenticationOauthClientScope": (
            "authenticationOauthClientScope",
        ),
        "authenticationOauthClientSecret": (
            "authenticationOauthClientSecret",
        ),
        "authenticationOauthClientTokenEndpoint": (
            "authenticationOauthClientTokenEndpoint",
        ),
    }

    result = map_available_fields(
        consumer,
        field_mapping
    )

    # Use the parent RDP name only when the API explicitly
    # associates this REST Consumer with that RDP.

    if (
        parent_rdp_name
        and "restDeliveryPointName" not in result
    ):
        result["restDeliveryPointName"] = parent_rdp_name

    return result


# ---------------------------------------------------------
# RDP Queue Binding mapping
# ---------------------------------------------------------

def build_queue_binding_object(
    binding: Dict[str, Any],
    parent_rdp_name: Optional[str] = None,
) -> Dict[str, Any]:

    field_mapping = {
        "restDeliveryPointName": (
            "restDeliveryPointName",
        ),
        "queueBindingName": (
            "queueBindingName",
            "queueName",
        ),
        "postRequestTarget": (
            "postRequestTarget",
            "requestTarget",
        ),
        "requestTargetEvaluation": (
            "requestTargetEvaluation",
        ),
    }

    result = map_available_fields(
        binding,
        field_mapping
    )

    if (
        parent_rdp_name
        and "restDeliveryPointName" not in result
    ):
        result["restDeliveryPointName"] = parent_rdp_name

    return result


# ---------------------------------------------------------
# Request Header mapping
# ---------------------------------------------------------

def build_request_header_objects(
    binding: Dict[str, Any],
    parent_rdp_name: Optional[str] = None,
) -> List[Dict[str, Any]]:

    headers = get_records(
        binding.get("requestHeaders")
    )

    # Also support headers returned directly as an array.
    if not headers and isinstance(
        binding.get("requestHeaders"),
        list
    ):
        headers = get_records(binding["requestHeaders"])

    result = []

    for header in headers:

        field_mapping = {
            "restDeliveryPointName": (
                "restDeliveryPointName",
            ),
            "queueBindingName": (
                "queueBindingName",
                "queueName",
            ),
            "protected": (
                "protected",
            ),
            "headerName": (
                "headerName",
                "name",
            ),
            "headerValue": (
                "headerValue",
                "value",
            ),
        }

        item = map_available_fields(
            header,
            field_mapping
        )

        if (
            parent_rdp_name
            and "restDeliveryPointName" not in item
        ):
            item["restDeliveryPointName"] = parent_rdp_name

        if item.get("headerName"):
            result.append(item)

    # Support APIs that return one header directly on the binding.
    if not headers:

        direct_header = map_available_fields(
            binding,
            {
                "restDeliveryPointName": (
                    "restDeliveryPointName",
                ),
                "queueBindingName": (
                    "queueBindingName",
                    "queueName",
                ),
                "protected": ("protected",),
                "headerName": ("headerName",),
                "headerValue": ("headerValue",),
            }
        )

        if (
            parent_rdp_name
            and "restDeliveryPointName" not in direct_header
        ):
            direct_header["restDeliveryPointName"] = parent_rdp_name

        if direct_header.get("headerName"):
            result.append(direct_header)

    return result


# ---------------------------------------------------------
# Complete deployment JSON
# ---------------------------------------------------------

def build_deployment_json(
    consumers: List[Dict[str, Any]],
    rdp_configurations: List[Dict[str, Any]],
    queue_bindings: List[Dict[str, Any]],
    profile_name_configurations: List[Dict[str, Any]],
) -> Dict[str, Any]:

    deployment = {

        "ClientProfile": {
            "Create": {}
        },

        "Queue": {
            "create": []
        },

        "Subscription": {
            "create": []
        },

        "RDP": {
            "create": []
        },

        "RestConsumer": {
            "create": []
        },

        "RDP_Queue_Binding": {
            "create": []
        },

        "RDP_Queue_Binding_Request_Headers": {
            "create": []
        }
    }

    # -----------------------------------------------------
    # Client Profile
    # -----------------------------------------------------

   deployment["ClientProfile"] = build_client_profile(
    rdp_configurations,
    profile_name_configurations,
)

    # -----------------------------------------------------
    # Queue and Subscription
    # -----------------------------------------------------

    queue_names = set()
    subscription_keys = set()

    for consumer in consumers:

        queue_object = build_queue_object(consumer)

        queue_name = queue_object.get("queueName")

        if queue_name and queue_name not in queue_names:

            deployment["Queue"]["create"].append(
                queue_object
            )

            queue_names.add(queue_name)

        subscription_object = build_subscription_object(
            consumer
        )

        if subscription_object:

            key = subscription_object["queueName"]

            if key not in subscription_keys:

                deployment["Subscription"]["create"].append(
                    subscription_object
                )

                subscription_keys.add(key)

            else:

                # Merge subscriptions when the same queue
                # appears in multiple consumer records.

                for existing in deployment["Subscription"]["create"]:

                    if existing["queueName"] == key:

                        existing["SUBSCRIPTION_LIST"] = list(
                            dict.fromkeys(
                                existing["SUBSCRIPTION_LIST"]
                                + subscription_object["SUBSCRIPTION_LIST"]
                            )
                        )

                        break

    # -----------------------------------------------------
    # RDP / REST Consumer
    # -----------------------------------------------------

    for configuration in rdp_configurations:

        rdp_object = build_rdp_object(configuration)

        rdp_name = rdp_object.get(
            "restDeliveryPointName"
        )

        if rdp_object:
            deployment["RDP"]["create"].append(
                rdp_object
            )

        # Extract nested REST Consumer information.

        rest_consumers = get_records(
            configuration.get("restConsumers")
        )

        if not rest_consumers and get_value(
            configuration,
            ("remoteHost", "host")
        ):
            rest_consumers = [configuration]

        for rest_consumer in rest_consumers:

            rest_object = build_rest_consumer_object(
                rest_consumer,
                rdp_name
            )

            if rest_object:
                deployment["RestConsumer"]["create"].append(
                    rest_object
                )

    # -----------------------------------------------------
    # RDP Queue Binding / Request Headers
    # -----------------------------------------------------

    for binding in queue_bindings:

        binding_object = build_queue_binding_object(
            binding
        )

        if binding_object:
            deployment["RDP_Queue_Binding"]["create"].append(
                binding_object
            )

        header_objects = build_request_header_objects(
            binding	
        )

        deployment[
            "RDP_Queue_Binding_Request_Headers"
        ]["create"].extend(header_objects)

    return deployment


# ---------------------------------------------------------
# Save JSON file
# ---------------------------------------------------------

def save_deployment_json(
    application_name: str,
    deployment: Dict[str, Any],
) -> str:

    # GitHub Actions checks out the repository into GITHUB_WORKSPACE.
    # Locally, the current working directory is used.
    repository_path = os.getenv(
        "GITHUB_WORKSPACE",
        os.getcwd()
    )

    output_folder = os.path.join(
        repository_path,
        OUTPUT_FOLDER
    )

    # Create scripts folder if it does not exist.
    os.makedirs(
        output_folder,
        exist_ok=True
    )

    # Fixed output filename.
    output_file = os.path.join(
        output_folder,
        OUTPUT_FILENAME
    )

    # Write deployment JSON.
    with open(
        output_file,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            deployment,
            file,
            indent=4,
            ensure_ascii=False
        )

        file.write("\n")

    print("\nGenerated Deployment JSON:")
    print(f"Repository Path : {repository_path}")
    print(f"Output Folder   : {OUTPUT_FOLDER}")
    print(f"Output File     : {output_file}")

    return output_file

# =========================================================
# Main
# =========================================================

def main() -> None:

    requested_application_name = get_application_name()

    print("\n" + "=" * 100)
    print("SOLACE EVENT PORTAL DEPLOYMENT JSON GENERATOR")
    print("=" * 100)

    print("\nRequested Application:", requested_application_name)

    # -----------------------------------------------------
    # Step 1: Find selected application
    # -----------------------------------------------------

    applications = get_all("applications")

    matching_applications = [
        app for app in applications
        if app.get("name", "").strip().casefold()
        == requested_application_name.casefold()
    ]

    if not matching_applications:
        raise ValueError(
            f"Application '{requested_application_name}' not found."
        )

    if len(matching_applications) > 1:
        raise ValueError(
            f"Multiple applications found with name "
            f"'{requested_application_name}'."
        )

    application = matching_applications[0]

    application_id = application.get("id")
    application_name = application.get("name")

    if not application_id:
        raise ValueError("Application ID is missing.")

    print("\nApplication Name:", application_name)
    print("Application ID  :", application_id)

    # -----------------------------------------------------
    # Step 2: Get application versions
    # -----------------------------------------------------

    versions = get_all(
        "applicationVersions",
        {
            "applicationIds": application_id
        }
    )

    print("\nApplication Versions:", len(versions))

    # -----------------------------------------------------
    # Step 3: Collect consumers and queue information
    # -----------------------------------------------------

    all_consumers = []
    all_rdp_configurations = []
    all_queue_bindings = []
    all_client_profile_name_configurations = []

    for version in versions:

        version_id = version.get("id")

        if not version_id:
            continue

        print(
            f"\nProcessing Application Version: "
            f"{version.get('version', 'Unknown')}"
        )

        # ---------------------------------------------
        # Consumers
        # ---------------------------------------------

        consumers = get_all(
            "consumers",
            {
                "applicationVersionIds": version_id
            }
        )

        all_consumers.extend(consumers)

        print("Consumers Found:", len(consumers))

        # ---------------------------------------------
        # Queue Binding Configuration
        # ---------------------------------------------

        for consumer in consumers:

            consumer_id = consumer.get("id")

            if not consumer_id:
                continue

            try:

                bindings = get_queue_binding_configurations(
                    str(consumer_id)
                )

                all_queue_bindings.extend(bindings)

                print(
                    f"Queue Bindings for "
                    f"{consumer.get('name', consumer_id)}:",
                    len(bindings)
                )

            except requests.RequestException as error:

                print(
                    f"WARNING: Queue Binding retrieval failed "
                    f"for {consumer_id}: {error}"
                )

        # ---------------------------------------------
        # RDP Configuration
        # ---------------------------------------------

        try:

            rdp_configurations = get_rdp_configurations(
                version_id
            )

            all_rdp_configurations.extend(
                rdp_configurations
            )

            print(
                "RDP Configurations:",
                len(rdp_configurations)
            )

        except requests.RequestException as error:

            print(
                f"WARNING: RDP retrieval failed: {error}"
            )

    # -----------------------------------------------------
    # Step 4: Remove duplicate API records
    # -----------------------------------------------------

    def remove_duplicates(
        records: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:

        unique_records = []
        seen = set()

        for record in records:

            key = json.dumps(
                record,
                sort_keys=True,
                ensure_ascii=False
            )

            if key not in seen:
                seen.add(key)
                unique_records.append(record)

        return unique_records

    all_consumers = remove_duplicates(all_consumers)

    all_rdp_configurations = remove_duplicates(
        all_rdp_configurations
    )

    all_queue_bindings = remove_duplicates(
        all_queue_bindings
    )

    # -----------------------------------------------------
    # Step 5: Generate deployment JSON
    # -----------------------------------------------------

    deployment_json = build_deployment_json(
        consumers=all_consumers,
        rdp_configurations=all_rdp_configurations,
        queue_bindings=all_queue_bindings
    )

    # -----------------------------------------------------
    # Step 6: Save JSON in script folder
    # -----------------------------------------------------

    output_file = save_deployment_json(
        application_name,
        deployment_json
    )
    # ---------------------------------------------
# Client Profile Name Configuration
# ---------------------------------------------

try:

    profile_name_configurations = (
        get_client_profile_name_configurations(
            version_id
        )
    )

    all_client_profile_name_configurations.extend(
        profile_name_configurations
    )

    print(
        "Client Profile Name Configurations:",
        len(profile_name_configurations)
    )

except requests.RequestException as error:

    print(
        "WARNING: Client Profile Name retrieval failed:",
        error
    )

    # -----------------------------------------------------
    # Step 7: Display summary
    # -----------------------------------------------------

    print("\n" + "=" * 100)
    print("DEPLOYMENT JSON GENERATION SUMMARY")
    print("=" * 100)

    print("\nApplication Name :", application_name)
    print("Application ID   :", application_id)

    print(
        "Client Profile   :",
        bool(deployment_json["ClientProfile"]["Create"])
    )

    print(
        "Queues           :",
        len(deployment_json["Queue"]["create"])
    )

    print(
        "Subscriptions    :",
        len(deployment_json["Subscription"]["create"])
    )

    print(
        "RDPs             :",
        len(deployment_json["RDP"]["create"])
    )

    print(
        "REST Consumers   :",
        len(deployment_json["RestConsumer"]["create"])
    )

    print(
        "Queue Bindings   :",
        len(deployment_json["RDP_Queue_Binding"]["create"])
    )

    print(
        "Request Headers  :",
        len(
            deployment_json[
                "RDP_Queue_Binding_Request_Headers"
            ]["create"]
        )
    )

    print("\nOutput File:", output_file)

    print("\n========== EXTRACTION COMPLETED ==========\n")
    # -----------------------------------------------------
    # Step 1: Retrieve applications and find exact match
    # -----------------------------------------------------

    applications = get_all("applications")

    matching_applications = [
        application
        for application in applications
        if application.get("name", "").strip().casefold()
        == requested_application_name.casefold()
    ]

    if not matching_applications:

        raise ValueError(
            f"Application '{requested_application_name}' "
            "was not found in Solace Event Portal."
        )

    if len(matching_applications) > 1:

        raise ValueError(
            f"Multiple applications found with the name "
            f"'{requested_application_name}'. "
            "Please use a unique application name."
        )

    # -----------------------------------------------------
    # Step 2: Select only requested application
    # -----------------------------------------------------

    application = matching_applications[0]

    application_id = application.get("id")

    application_name = application.get(
        "name",
        "Unknown"
    )

    domain_id = application.get(
        "applicationDomainId"
    )

    if not application_id:

        raise ValueError(
            "Application ID is missing for "
            f"'{application_name}'."
        )

    print("\n" + "=" * 110)

    print("\nApplication Name :", application_name)
    print("Application ID   :", application_id)
    print("Domain ID        :", domain_id or "Not available")

    # -----------------------------------------------------
    # Step 3: Retrieve application versions
    # -----------------------------------------------------

    versions = get_all(
        "applicationVersions",
        {
            "applicationIds": application_id
        }
    )

    if not versions:

        print("\nNo application versions found.")

        print(
            "\n========== EXTRACTION COMPLETED ==========\n"
        )

        return

    print("\nTotal Application Versions:", len(versions))

    # -----------------------------------------------------
    # Step 4: Process only selected application versions
    # -----------------------------------------------------

    for version in versions:

        version_id = version.get("id")

        version_number = version.get(
            "version",
            "Unknown"
        )

        print("\n" + "=" * 110)

        print("\nApplication Name :", application_name)
        print("Application ID   :", application_id)
        print("Version          :", version_number)
        print("Version ID       :", version_id)

        # ---------------------------------------------
        # Published Events
        # ---------------------------------------------

        print_events(
            "Published Events",
            version.get(
                "declaredProducedEventVersionIds",
                []
            )
        )

        # ---------------------------------------------
        # Consumed Events
        # ---------------------------------------------

        print_events(
            "Consumed Events",
            version.get(
                "declaredConsumedEventVersionIds",
                []
            )
        )

        # ---------------------------------------------
        # Consumers / Queues / Subscriptions
        # ---------------------------------------------

        if version_id:

            print_consumers(version_id)

            # -----------------------------------------
            # Queue Binding and RDP Configuration
            # -----------------------------------------

            print_rdp_configurations(version_id)

        else:

            print("\nQueue / Consumer Details:")
            print("  Version ID is missing")

            print("\nRDP Runtime Configuration:")
            print("  Version ID is missing")

        print("\n" + "-" * 110)

    print(
        "\n========== EXTRACTION COMPLETED ==========\n"
    )


# =========================================================
# Execute
# =========================================================

if __name__ == "__main__":
    try:
        main()

    except KeyboardInterrupt:
        print("\nExecution cancelled.", file=sys.stderr)
        sys.exit(130)

    except requests.RequestException as error:
        print(
            f"\nSolace API Error: {error}",
            file=sys.stderr,
        )
        sys.exit(1)

    except Exception as error:
        print(
            f"\nExecution Error: {error}",
            file=sys.stderr,
        )
        sys.exit(1)

    finally:
        session.close()
