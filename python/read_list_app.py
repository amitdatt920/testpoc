
import os
import requests
import json

# =========================================================
# Solace Event Portal Configuration
# =========================================================

BASE_URL = "https://api.solace.cloud/api/v2/architecture"

TOKEN = os.getenv("SOLACE_EVENT_PORTAL_TOKEN")

if not TOKEN:
    raise ValueError("SOLACE_EVENT_PORTAL_TOKEN is missing")

session = requests.Session()
session.headers.update({
    "Authorization": f"Bearer {TOKEN}",
    "Accept": "application/json"
})


# =========================================================
# API GET
# =========================================================

def api_get(endpoint, params=None):

    response = session.get(
        f"{BASE_URL}/{endpoint}",
        params=params,
        timeout=30
    )

    response.raise_for_status()

    result = response.json()

    return result.get("data", result)


# =========================================================
# Read all pages
# =========================================================

def get_all(endpoint, extra_params=None):

    records = []
    page = 1

    while True:

        params = {
            "pageSize": 100,
            "pageNumber": page
        }

        if extra_params:
            params.update(extra_params)

        data = api_get(endpoint, params)

        if not isinstance(data, list) or not data:
            break

        records.extend(data)

        if len(data) < 100:
            break

        page += 1

    return records


# =========================================================
# Event lookup
# =========================================================

event_cache = {}

def get_event_name(event_version_id):

    if event_version_id in event_cache:
        return event_cache[event_version_id]

    try:

        version = api_get(
            f"eventVersions/{event_version_id}"
        )

        event_id = version.get("eventId")

        if event_id:

            event = api_get(f"events/{event_id}")

            event_name = event.get("name", event_id)

        else:
            event_name = version.get("name", event_version_id)

        event_cache[event_version_id] = event_name

        return event_name

    except requests.RequestException:
        return event_version_id


# =========================================================
# Extract subscription values
# =========================================================

def subscription_value(subscription):

    if isinstance(subscription, str):
        return subscription

    if isinstance(subscription, dict):

        # Check common topic/address representations
        for key in (
            "topic",
            "topicName",
            "subscription",
            "name"
        ):

            if subscription.get(key):
                return str(subscription[key])

        address = subscription.get("address")

        if isinstance(address, dict):

            levels = address.get("addressLevels", [])

            if levels:

                return "/".join(
                    level.get("name", "")
                    for level in levels
                )

        if isinstance(address, str):
            return address

        # Preserve unknown subscription structure
        return json.dumps(subscription)

    return str(subscription)


# =========================================================
# Main
# =========================================================

def main():

    print("\n========== SOLACE EVENT PORTAL APPLICATION REPORT ==========\n")

    # 1. Application Domains
    domains = get_all("applicationDomains")

    domain_map = {
        d.get("id"): d.get("name")
        for d in domains
    }

    # 2. Applications
    applications = get_all("applications")

    print("Total Application Domains:", len(domains))
    print("Total Applications:", len(applications))

    print("\n" + "=" * 110)

    # 3. Process each application
    for app in applications:

        app_id = app.get("id")
        app_name = app.get("name")
        domain_id = app.get("applicationDomainId")

        domain_name = domain_map.get(domain_id, "Unknown")

        print("\nDomain Name      :", domain_name)
        print("Application Name :", app_name)

        # -------------------------------------------------
        # 4. Read Application Versions
        # -------------------------------------------------

        versions = get_all(
            "applicationVersions",
            {"applicationIds": app_id}
        )

        if not versions:
            print("Version          : No versions found")
            print("=" * 110)
            continue

        for version in versions:

            version_id = version.get("id")
            version_number = version.get("version", "Unknown")

            print("\nVersion          :", version_number)
            print("Version ID       :", version_id)

            # -------------------------------------------------
            # 5. Published Events
            # -------------------------------------------------

            produced_ids = version.get(
                "declaredProducedEventVersionIds", []
            )

            print("\nPublished Events:")

            if produced_ids:

                for event_id in produced_ids:
                    print("  -", get_event_name(event_id))

            else:
                print("  No published events")

            # -------------------------------------------------
            # 6. Consumed Events
            # -------------------------------------------------

            consumed_ids = version.get(
                "declaredConsumedEventVersionIds", []
            )

            print("\nConsumed Events:")

            if consumed_ids:

                for event_id in consumed_ids:
                    print("  -", get_event_name(event_id))

            else:
                print("  No consumed events")

            # -------------------------------------------------
            # 7. Read Consumers / Queue Information
            # -------------------------------------------------

            consumers = get_all(
                "consumers",
                {"applicationVersionIds": version_id}
            )

            print("\nQueue / Consumer Details:")

            if not consumers:
                print("  No consumers found")

            for consumer in consumers:

                consumer_name = consumer.get(
                    "name", "Unknown"
                )

                consumer_type = consumer.get(
                    "consumerType", "Unknown"
                )

                print("\n  Queue / Consumer Name :", consumer_name)
                print("  Consumer Type         :", consumer_type)

                # -------------------------------------------------
                # 8. Queue Subscriptions
                # -------------------------------------------------

                subscriptions = consumer.get(
                    "subscriptions", []
                )

                print("  Queue Subscriptions:")

                if subscriptions:

                    for sub in subscriptions:

                        print(
                            "    -",
                            subscription_value(sub)
                        )

                else:
                    print("    No subscriptions found")

            print("\n" + "-" * 110)

    print("\n========== EXTRACTION COMPLETED ==========\n")


# =========================================================
# Execute
# =========================================================

if __name__ == "__main__":
    try:
        main()

    except requests.RequestException as error:
        print("\nSolace API Error:", error)

    except Exception as error:
        print("\nExecution Error:", error)
