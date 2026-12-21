"""Anonymous browser readback for the final revision of the issue #149 canary."""
from datetime import datetime
from urllib.parse import urlsplit

from test_production_moss import (
    MON, PRODUCTION_ENDPOINT, RESULTS_JSON, browser_queries, load_fixtures,
)
from rdflib.namespace import RDF

ORIGIN = "https://kg-catalog.dbpedia.org"
FETCH = """async ({url, query, monitoring, format}) => {
    const params = new URLSearchParams({query, format: monitoring ? format : 'json'});
    if (monitoring) params.set('timeout', '0');
    const r = await fetch(url + '?' + params, {
        credentials: 'omit', cache: 'no-store', redirect: 'error',
        headers: {Accept: format}, signal: AbortSignal.timeout(30000)
    });
    if (r.status !== 200 || r.headers.get('X-SQL-State') || r.headers.get('X-SPARQL-MaxRows'))
        throw new Error('Canary query failed');
    return (await r.json()).results.bindings;
}"""


def verify_page(page, graphs):
    if page.evaluate("location.origin") != ORIGIN:
        raise ValueError("Unexpected browser origin")
    results = {}
    for name, query in browser_queries(graphs).items():
        monitoring = name.startswith("monitoring")
        rows = page.evaluate(FETCH, {"url": PRODUCTION_ENDPOINT + "/sparql", "query": query,
                                     "monitoring": monitoring, "format": RESULTS_JSON})
        if monitoring and (not rows or rows.pop().get("complete", {}).get("value") != "1"):
            raise ValueError(f"Incomplete browser result: {name}")
        results[name] = [{key: value["value"] for key, value in row.items()} for row in rows]

    if results["kg"] != [{"size": "4096", "frequency": "2", "keyword": "issue-149-stage-b-v2"}]:
        raise ValueError("Unexpected browser KG revision")
    if results["total"] != [{"bytes": "8192"}]:
        raise ValueError("Unexpected browser aggregate")
    expected = []
    for view in ("access", "integrity"):
        graph = graphs[view]
        subject = next(graph.subjects(RDF.type, MON.Check))
        expected.append({"index": "0", "view": view, "observation": str(subject),
                         "outcome": str(graph.value(subject, MON.outcome)),
                         "checkedAt": graph.value(subject, MON.checkedAt).toPython()})
    distribution = str(graph.value(subject, MON.distribution))
    if results["monitoringInventory"] != [{"distribution": distribution}]:
        raise ValueError("Unexpected browser monitoring inventory")
    for row in results["monitoring"]:
        row["checkedAt"] = datetime.fromisoformat(row["checkedAt"].replace("Z", "+00:00"))
    if sorted(results["monitoring"], key=lambda row: row["view"]) != expected:
        raise ValueError("Unexpected browser monitoring history")


def main():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(service_workers="block")

        def allow_request(route):
            request = route.request
            url = urlsplit(request.url)
            if request.method == "GET" and (
                request.url == ORIGIN + "/" or
                (url.scheme + "://" + url.netloc == PRODUCTION_ENDPOINT and url.path == "/sparql")
            ):
                route.continue_()
            else:
                route.abort()

        page.route("**/*", allow_request)
        response = page.goto(ORIGIN + "/", wait_until="domcontentloaded")
        if response is None or response.status != 200:
            raise ValueError("Catalog origin unavailable")
        verify_page(page, load_fixtures())
        print("Browser verified final KG, aggregate, inventory and monitoring history.")
        browser.close()


if __name__ == "__main__":
    main()
