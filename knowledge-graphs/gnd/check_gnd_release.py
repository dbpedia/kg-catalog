#!/usr/bin/env python3
import yaml
import requests
import sys
import os


# Path to your YAML file
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
metadata_file = os.path.join(SCRIPT_DIR, "metadata.yaml")


def main():

    try:
        with open(metadata_file, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except FileNotFoundError:
        print(f"❌ Error: GND {metadata_file} not found.")
        sys.exit(1)
    except yaml.YAMLError as e:
        print(f"❌ Error parsing GND {metadata_file}: {e}")
        sys.exit(1)

    # Extract required metadata fields
    databus_account = data.get("databus-account")
    group_id = data.get("id")

    if not databus_account or not group_id:
        print("❌ Missing required fields (databus-account or id) in metadata.yaml")
        sys.exit(1)

    try:
        artifacts = data.get("artifacts", [])
        if not artifacts:
            raise ValueError("No artifacts found in metadata.yaml")

        first_artifact = artifacts[0]
        versions = first_artifact.get("versions", [])
        if not versions:
            raise ValueError("No versions found in artifact")

        first_version = versions[0]
        distributions = first_version.get("distributions", [])
        if not distributions:
            raise ValueError("No distributions found in version")

        file_url = distributions[0].get("file")
        if not file_url:
            raise ValueError("No file URL found in distribution")

    except (KeyError, IndexError, ValueError) as e:
        print(f"❌ Error extracting file URL: {e}")
        sys.exit(1)

    # Show which URL will be checked
    print(f"🔍 Checking file URL: {file_url}")

    # Check if the file is reachable
    try:
        response = requests.head(file_url, allow_redirects=True, timeout=10)
        if response.status_code == 200:
            print("✅ The current GND release is valid.")
            return
        else:
            print(f"⚠️ The current GND release is no longer available. (status: {response.status_code})")
    except requests.RequestException as e:
        print(f"⚠️ The current GND release is no longer available. (Error accessing file: {e})")

    # Report only: published records are preserved even when files become inaccessible.
    sys.exit(1)

if __name__ == "__main__":
    main()
