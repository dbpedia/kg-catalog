import re

import requests
from rdflib import URIRef, Literal
from moss_entry import MOSS, read_entry, save_entry
from moss_target import moss_origin
from rdflib.namespace import XSD


DATABUS_ENDPOINT = "https://databus.dbpedia.org/sparql"

KG_CATALOG = "https://databus.dbpedia.org/knowledge-graph-catalog"


def sparql(query):
    """
    Execute SPARQL query against Databus
    """

    print("\n========== SPARQL REQUEST ==========")
    print(query)

    r = requests.get(
        DATABUS_ENDPOINT,
        params={
            "query": query,
            "format": "json"
        },
        timeout=60
    )

    print("STATUS:", r.status_code)

    r.raise_for_status()

    return r.json()


def get_kgs():

    query = f"""
PREFIX databus: <https://dataid.dbpedia.org/databus#>

SELECT DISTINCT ?kg
WHERE {{
    ?kg databus:account <{KG_CATALOG}> .
    ?kg a databus:Group .
}}
"""

    result = sparql(query)

    return [
        x["kg"]["value"]
        for x in result["results"]["bindings"]
    ]


def get_updates_last_180_days(kg):

    query = f"""
PREFIX databus: <https://dataid.dbpedia.org/databus#>
PREFIX dct: <http://purl.org/dc/terms/>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>

SELECT (COUNT(DISTINCT ?version) AS ?updatesLast180Days)
WHERE {{

  ?version databus:group <{kg}> ;
           dct:issued ?issued .

  FILTER(?issued >= NOW() - "P180D"^^xsd:dayTimeDuration && ?issued <= NOW())

}}
"""

    result = sparql(query)

    try:
        bindings = result["results"]["bindings"]
        if not isinstance(bindings, list) or len(bindings) != 1:
            raise ValueError("Expected exactly one release count")
        value = bindings[0]["updatesLast180Days"]["value"]
    except (KeyError, TypeError) as error:
        raise ValueError("Malformed release count response") from error

    if not isinstance(value, str) or not re.fullmatch(r"\+?[0-9]+", value):
        raise ValueError("Invalid release count")
    return int(value)


def publish_frequency(kg, updates, *, endpoint=None):
    endpoint = moss_origin() if endpoint is None else endpoint
    graph = read_entry(kg, "kg-metadata", endpoint=endpoint)
    subject = URIRef(kg)
    value = Literal(updates, datatype=XSD.integer)
    if set(graph.objects(subject, MOSS.updatesLast180Days)) == {value}:
        return
    graph.set((subject, MOSS.updatesLast180Days, value))
    save_entry(kg, "kg-metadata", graph, endpoint=endpoint)


def main():
    endpoint = moss_origin()
    failed = []
    for kg in get_kgs():
        try:
            publish_frequency(kg, get_updates_last_180_days(kg), endpoint=endpoint)
        except Exception as error:
            print(f"FAILED: {kg}: {error}")
            failed.append(kg)
    if failed:
        raise SystemExit(f"Update frequency failed for {len(failed)} groups")


if __name__ == "__main__":
    main()
