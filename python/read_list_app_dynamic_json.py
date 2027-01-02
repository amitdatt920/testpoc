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
            "value",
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


def get_client_profile_name_configurations(
    application_version_id: str,
) -> List[Dict[str, Any]]:
    """Retrieve Client Profile Name configurations for an application version."""

    return get_all(
        CLIENT_PROFILE_NAME_ENDPOINT,
        {"entityIds": application_version_id},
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
# Configuration normalization helpers
# ---------------------------------------------------------

def config_payload(record: Dict[str, Any]) -> Dict[str, Any]:
    """Return the resolved configuration payload, falling back to value."""
    if not isinstance(record, dict):
        return {}
    for key in ("resolvedValue", "value"):
        payload = record.get(key)
        if isinstance(payload, dict) and payload:
            return payload
    return record


def nested_config(record: Dict[str, Any], *keys: str) -> Dict[str, Any]:
    """Find a named nested configuration in resolvedValue/value or record."""
    payload = config_payload(record)
    for source in (payload, record):
        for key in keys:
            value = source.get(key) if isinstance(source, dict) else None
            if isinstance(value, dict):
                return value
    return {}


def rdp_name_from_config(record: Dict[str, Any]) -> Optional[str]:
    payload = config_payload(record)
    rdp_config = nested_config(record, "restDeliveryPointConfiguration")
    name = get_value(rdp_config, ("restDeliveryPointName", "name"))
    if not name:
        name = get_value(payload, ("restDeliveryPointName", "rdpName"))
    if not name:
        name = get_value(record, ("restDeliveryPointName", "rdpName", "identifier"))
    return str(name) if name else None


# ---------------------------------------------------------
# Client Profile mapping
# ---------------------------------------------------------

def extract_client_profile_names(record: Any) -> List[str]:
    names: List[str] = []
    if isinstance(record, dict):
        for candidate in (
            record.get("identifier"),
            (record.get("resolvedValue") or {}).get("clientProfileName")
                if isinstance(record.get("resolvedValue"), dict) else None,
            (record.get("value") or {}).get("clientProfileName")
                if isinstance(record.get("value"), dict) else None,
        ):
            if isinstance(candidate, str) and candidate.strip():
                if candidate.strip() not in names:
                    names.append(candidate.strip())
    return names


def build_client_profile(
    rdp_configurations: List[Dict[str, Any]],
    profile_name_configurations: List[Dict[str, Any]],
) -> Dict[str, Any]:
    profile_names = []
    for configuration in profile_name_configurations:
        for name in extract_client_profile_names(configuration):
            if name not in profile_names:
                profile_names.append(name)

    if not profile_names:
        for configuration in rdp_configurations:
            payload = config_payload(configuration)
            name = get_value(payload, ("clientProfileName",))
            if isinstance(name, str) and name.strip() and name not in profile_names:
                profile_names.append(name.strip())

    if len(profile_names) > 1:
        print("WARNING: Multiple Client Profiles found:", profile_names)

    return {
        "clientProfile": {
            "create": [
                {
                    "name": name,
                    "allowGuaranteedMsgSendEnabled": True,
                    "allowGuaranteedMsgReceiveEnabled": True,
                    "compressionEnabled": True,
                    "replicationAllowClientConnectWhenStandbyEnabled": False,
                    "allowTransactedSessionsEnabled": True,
                    "allowBridgeConnectionsEnabled": True,
                    "allowGuaranteedEndpointCreateEnabled": True,
                    "allowSharedSubscriptionsEnabled": False,
                }
                for name in profile_names
            ]
        }
    }


# ---------------------------------------------------------
# RDP / REST Consumer mapping
# ---------------------------------------------------------

def build_rdp_object(
    configuration: Dict[str, Any],
    client_profile_name: Optional[str],
) -> Dict[str, Any]:
    name = rdp_name_from_config(configuration)
    if not name:
        return {}
    result = {}
    if client_profile_name:
        result["clientProfileName"] = client_profile_name
    result["enabled"] = True
    result["restDeliveryPointName"] = name
    return result


def build_rest_consumer_object(
    consumer: Dict[str, Any],
    parent_rdp_name: Optional[str] = None,
) -> Dict[str, Any]:
    payload = consumer
    if isinstance(consumer.get("restConsumerConfiguration"), dict):
        payload = consumer["restConsumerConfiguration"]
    result = {
        "restDeliveryPointName": parent_rdp_name,
    }
    aliases = {
        "restConsumerName": ("restConsumerName", "name"),
        "remoteHost": ("remoteHost", "host"),
        "remotePort": ("remotePort", "port"),
        "httpMethod": ("httpMethod",),
        "tlsEnabled": ("tlsEnabled",),
        "outgoingConnectionCount": ("outgoingConnectionCount",),
        "authenticationScheme": ("authenticationScheme",),
        "authenticationOauthClientId": ("authenticationOauthClientId",),
        "authenticationOauthClientScope": ("authenticationOauthClientScope",),
        "authenticationOauthClientSecret": ("authenticationOauthClientSecret",),
        "authenticationOauthClientTokenEndpoint": ("authenticationOauthClientTokenEndpoint",),
    }
    for target, keys in aliases.items():
        value = get_value(payload, keys)
        if value is not None:
            if target == "authenticationOauthClientSecret" and value == "<encrypted>":
                value = "{authenticationOauthClientSecret}"
            if target == "httpMethod" and isinstance(value, str):
                value = value.lower()
            result[target] = value

    # This field is not present in the sample Event Portal response;
    # use the requested deployment-template default when it is absent.
    result.setdefault("outgoingConnectionCount", 10)
    return {k: v for k, v in result.items() if v is not None}


# ---------------------------------------------------------
# Queue, Subscription and Queue Binding mapping
# ---------------------------------------------------------

def build_queue_object(
    consumer: Dict[str, Any],
    rdp_name: Optional[str],
) -> List[Dict[str, Any]]:
    queue_name = get_value(consumer, ("queueName", "name"))
    if not queue_name:
        return []
    queue_name = str(queue_name)
    owner = f"#rdp/{rdp_name}" if rdp_name else None
    dead_queue = f"dm{queue_name}"
    dmq = {
        "queueName": dead_queue,
        "owner": owner,
        "permission": "consume",
        "egressEnabled": True,
    }
    main_queue = {
        "queueName": queue_name,
        "deadMsgQueue": dead_queue,
        "owner": owner,
        "permission": "no-access",
        "egressEnabled": True,
        "accessType": "exclusive",
        "maxRedeliveryCount": 4,
    }
    return [
        {k: v for k, v in dmq.items() if v is not None},
        {k: v for k, v in main_queue.items() if v is not None},
    ]


def build_subscription_object(consumer: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    queue_name = get_value(consumer, ("queueName", "name"))
    subscriptions = consumer.get("subscriptions", [])
    if not queue_name or not isinstance(subscriptions, list):
        return None
    items = []
    seen = set()
    for subscription in subscriptions:
        if isinstance(subscription, dict):
            topic = subscription_value(subscription)
            kind = subscription.get("subscriptionType", "topic")
        else:
            topic = subscription_value(subscription)
            kind = "topic"
        if topic and topic not in seen:
            items.append({"subscriptionType": kind or "topic", "value": topic})
            seen.add(topic)
    return {"queueName": queue_name, "SUBSCRIPTION_LIST": items} if items else None


def binding_payload(binding: Dict[str, Any]) -> Dict[str, Any]:
    payload = config_payload(binding)
    nested = payload.get("queueBindingConfiguration")
    return nested if isinstance(nested, dict) else payload


def build_queue_binding_object(
    binding: Dict[str, Any],
    consumer: Dict[str, Any],
    rdp_name: Optional[str],
) -> Dict[str, Any]:
    payload = binding_payload(binding)
    queue_name = get_value(consumer, ("name", "queueName"))
    result = {
        "restDeliveryPointName": rdp_name,
        "queueBindingName": queue_name,
    }
    for field in ("postRequestTarget", "requestTargetEvaluation"):
        value = payload.get(field)
        if value is not None:
            # The requested deployment format expects substitution-expressions
            # where the Event Portal configuration has an evaluation setting.
            result[field] = value
    return {k: v for k, v in result.items() if v is not None}


def build_request_header_objects(
    binding: Dict[str, Any],
    consumer: Dict[str, Any],
    rdp_name: Optional[str],
) -> List[Dict[str, Any]]:
    payload = config_payload(binding)
    headers = get_records(payload.get("requestHeaders"))
    queue_name = get_value(consumer, ("name", "queueName"))
    result = []
    for header in headers:
        name = header.get("headerName")
        if not name:
            continue
        result.append({
            "restDeliveryPointName": rdp_name,
            "queueBindingName": queue_name,
            "protected": bool(header.get("protected", False)),
            "headerName": name,
            "headerValue": header.get("headerValue", ""),
        })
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
    profile_section = build_client_profile(
        rdp_configurations, profile_name_configurations
    )["clientProfile"]
    profile_names = [item["name"] for item in profile_section["create"]]
    client_profile_name = profile_names[0] if len(profile_names) == 1 else None

    deployment = {
        "clientProfile": profile_section,
        "RDP": {"create": []},
        "RestConsumer": {"create": []},
        "Queue": {"create": []},
        "Subscription": {"create": []},
        "RDP_Queue_Binding": {"create": []},
        "RDP_Queue_Binding_Request_Headers": {"create": []},
    }

    # Resolve the single RDP name from the Event Portal configuration.
    rdp_names = []
    for configuration in rdp_configurations:
        name = rdp_name_from_config(configuration)
        if name and name not in rdp_names:
            rdp_names.append(name)
    rdp_name = rdp_names[0] if rdp_names else None

    for configuration in rdp_configurations:
        rdp_object = build_rdp_object(configuration, client_profile_name)
        if rdp_object and rdp_object not in deployment["RDP"]["create"]:
            deployment["RDP"]["create"].append(rdp_object)
        payload = config_payload(configuration)
        rest_consumers = get_records(payload.get("restConsumers"))
        for rest_consumer in rest_consumers:
            item = build_rest_consumer_object(rest_consumer, rdp_name_from_config(configuration))
            if item.get("restConsumerName") and item not in deployment["RestConsumer"]["create"]:
                deployment["RestConsumer"]["create"].append(item)

    consumer_by_id = {str(c.get("id")): c for c in consumers if c.get("id")}
    queue_seen = set()
    subscription_by_queue = {}
    for consumer in consumers:
        queue_name = get_value(consumer, ("name", "queueName"))
        if not queue_name:
            continue
        if queue_name not in queue_seen:
            deployment["Queue"]["create"].extend(build_queue_object(consumer, rdp_name))
            queue_seen.add(queue_name)
        sub = build_subscription_object(consumer)
        if sub:
            existing = subscription_by_queue.get(queue_name)
            if existing is None:
                subscription_by_queue[queue_name] = sub
            else:
                old = existing["SUBSCRIPTION_LIST"]
                for entry in sub["SUBSCRIPTION_LIST"]:
                    if entry not in old:
                        old.append(entry)

    for binding in queue_bindings:
        consumer = consumer_by_id.get(str(binding.get("entityId", "")))
        if consumer is None:
            # Some tenants return consumer ID in contextId or entity reference.
            consumer = next((c for c in consumers if c.get("name") == binding.get("identifier")), None)
        if consumer is None:
            continue
        binding_object = build_queue_binding_object(binding, consumer, rdp_name)
        if binding_object.get("queueBindingName") and binding_object not in deployment["RDP_Queue_Binding"]["create"]:
            deployment["RDP_Queue_Binding"]["create"].append(binding_object)
        deployment["RDP_Queue_Binding_Request_Headers"]["create"].extend(
            build_request_header_objects(binding, consumer, rdp_name)
        )

    deployment["Subscription"]["create"] = list(subscription_by_queue.values())
    return deployment


# ---------------------------------------------------------
# Save JSON file
# ---------------------------------------------------------

def save_deployment_json(
    application_name: str,
    deployment: Dict[str, Any],
) -> str:

    repository_path = os.getenv("GITHUB_WORKSPACE", os.getcwd())
    output_folder = os.path.join(repository_path, OUTPUT_FOLDER)
    os.makedirs(output_folder, exist_ok=True)
    output_file = os.path.join(output_folder, OUTPUT_FILENAME)

    with open(output_file, "w", encoding="utf-8") as file:
        json.dump(
            deployment,
            file,
            indent=4,
            ensure_ascii=False,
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

        # ---------------------------------------------
        # Client Profile Name / Access Control Configuration
        # ---------------------------------------------

        try:
            profile_name_configurations = (
                get_client_profile_name_configurations(version_id)
            )

            all_client_profile_name_configurations.extend(
                profile_name_configurations
            )

            print(
                "Client Profile Name Configurations:",
                len(profile_name_configurations),
            )

            # Print the raw records to make API schema troubleshooting easier.
            for profile_record in profile_name_configurations:
                print("Client Profile Name API record:")
                print_nested(profile_record, indent=4)

        except requests.RequestException as error:
            print(
                "WARNING: Client Profile Name retrieval failed:",
                error,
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

    all_client_profile_name_configurations = remove_duplicates(
        all_client_profile_name_configurations
    )

    # -----------------------------------------------------
    # Step 5: Generate deployment JSON
    # -----------------------------------------------------

    deployment_json = build_deployment_json(
        consumers=all_consumers,
        rdp_configurations=all_rdp_configurations,
        queue_bindings=all_queue_bindings,
        profile_name_configurations=(
            all_client_profile_name_configurations
        ),
    )

    # -----------------------------------------------------
    # Step 6: Save JSON in script folder
    # -----------------------------------------------------

    output_file = save_deployment_json(
        application_name,
        deployment_json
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
        bool(deployment_json["clientProfile"]["create"])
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
