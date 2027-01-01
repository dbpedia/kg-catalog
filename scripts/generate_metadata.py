import os
from pathlib import Path

import yaml


from issue_form import parse_issue_fields


fields = parse_issue_fields(os.environ.get("ISSUE_BODY", ""))


def clean_yaml(text):
    """
    Remove Markdown YAML fences.

    Converts:

    ```yaml
    - artifact: example
    ```

    into pure YAML.
    """

    if not text:
        return text

    text = text.strip()

    if text.startswith("```"):

        lines = text.splitlines()

        if lines[0].strip().startswith("```"):
            lines = lines[1:]

        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]

        text = "\n".join(lines)

    return text.strip()


# --------------------------------------------------
# Extract fields
# --------------------------------------------------

kg_id = fields.get(
    "KG ID"
)

title = fields.get(
    "KG Title"
)

abstract = fields.get(
    "KG Short Abstract"
)

description = fields.get(
    "KG Full Description"
)

license_url = fields.get(
    "License"
)

homepage = fields.get(
    "KG Homepage"
)

domain = fields.get(
    "KG Primary Domain"
)

keywords_text = fields.get(
    "Keywords"
)

sparql_url = fields.get(
    "SPARQL Endpoint URL"
)

maintainer_name = fields.get(
    "KG Maintainer Name"
)

maintainer_contact = fields.get(
    "KG Maintainer Contact"
)

maintainer_github = fields.get(
    "KG Maintainer GitHub Username"
)

artifacts_text = fields.get(
    "KG Content (Artifacts, Versions and Distributions)"
)


# --------------------------------------------------
# Validate required fields
# --------------------------------------------------

required_fields = {

    "KG ID":
        kg_id,

    "KG Title":
        title,

    "KG Short Abstract":
        abstract,

    "KG Full Description":
        description,

    "License":
        license_url,

    "KG Homepage":
        homepage,

    "KG Primary Domain":
        domain,

    "Keywords":
        keywords_text,

    "KG Content":
        artifacts_text
}


missing_fields = [

    name
    for name, value in required_fields.items()
    if not value

]


if missing_fields:

    raise ValueError(
        "Missing required fields: "
        + ", ".join(missing_fields)
    )


# --------------------------------------------------
# Parse keywords
# --------------------------------------------------

keywords = [

    x.strip()

    for x in keywords_text.split(",")

    if x.strip()

]


# --------------------------------------------------
# Parse artifacts
# --------------------------------------------------

artifacts = []

if artifacts_text:

    artifacts = yaml.safe_load(
        clean_yaml(
            artifacts_text
        )
    )


    # Ensure every distribution has status: pending

    if artifacts:

        for artifact in artifacts:

            for version in artifact.get(
                "versions",
                []
            ):

                for distribution in version.get(
                    "distributions",
                    []
                ):

                    distribution["status"] = "pending"


# --------------------------------------------------
# Build metadata YAML
# --------------------------------------------------

metadata = {

    "databus-account":
        "knowledge-graph-catalog",

    "id":
        kg_id,

    "title":
        title,

    "abstract":
        abstract,

    "description":
        description,

    "moss-publish":
        True,

    "databus-publish":
        True,

    "license":
        license_url,

    "homepage":
        homepage,

    "domains":
        [
            domain
        ],

    "keywords":
        keywords,

    "artifacts":
        artifacts

}


# --------------------------------------------------
# Optional SPARQL endpoint
# --------------------------------------------------

if sparql_url:

    metadata["sparql"] = [

        {
            "name":
                "main",

            "url":
                sparql_url
        }

    ]


# --------------------------------------------------
# Optional maintainer
# --------------------------------------------------

if any([

    maintainer_name,

    maintainer_contact,

    maintainer_github

]):

    maintainer = {}


    if maintainer_name:

        maintainer["name"] = maintainer_name


    if maintainer_contact:

        maintainer["contact"] = maintainer_contact


    if maintainer_github:

        maintainer["github"] = maintainer_github


    metadata["maintainers"] = [

        maintainer

    ]


# --------------------------------------------------
# Create output directory
# --------------------------------------------------

output_dir = Path(
    "knowledge-graphs"
) / kg_id


output_dir.mkdir(
    parents=True,
    exist_ok=True
)


output_file = (
    output_dir /
    "metadata.yaml"
)


# --------------------------------------------------
# Write YAML
# --------------------------------------------------

with output_file.open(
    "w",
    encoding="utf-8"
) as f:

    yaml.dump(
        metadata,
        f,
        allow_unicode=True,
        sort_keys=False
    )


print(
    f"Generated {output_file}"
)
