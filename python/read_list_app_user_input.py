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
# Main
# =========================================================

def main() -> None:

    requested_application_name = get_application_name()

    print(
        "\n========== SOLACE EVENT PORTAL "
        "APPLICATION REPORT ==========\n"
    )

    print(
        "Requested Application Name:",
        requested_application_name
    )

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
