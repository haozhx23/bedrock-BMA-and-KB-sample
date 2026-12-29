"""Generate a fictional product catalog and original Markdown sources."""

import json
import sqlite3
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data"
PRODUCTS = ("LAB120", "LAB240", "LAB360")

# Model, category, rated clients, US watts, EN watts, Wi-Fi 7, mesh.
SPECS = (
    ("LAB120", "ceiling-mount", 180, 11, 11, False, True),
    ("LAB240", "ceiling-mount", 350, 19, 17, True, True),
    ("LAB360", "campus", 620, 26, 24, True, False),
)


def add_document(documents, doc_id, title, body, kind, scope, model, version=""):
    filename = f"{doc_id}.md"
    source = f"# {title}\n\nFictional sample documentation.\n\n{body}\n"
    for directory in ("documents", "raw"):
        (DATA / directory / filename).write_text(source, encoding="utf-8")
    doc = {
        "id": doc_id,
        "title": title,
        "file": filename,
        "original_file": filename,
        "source_url": f"/raw/{filename}",
        "doc_type": kind,
        "site_scope": scope,
        "product_model": model,
        "version": version,
        "page_number": None,
    }
    documents.append(doc)
    return doc


def main():
    for directory in ("documents", "raw"):
        (DATA / directory).mkdir(parents=True, exist_ok=True)

    documents = []
    with sqlite3.connect(DATA / "products.sqlite3") as conn:
        conn.executescript("""
            BEGIN;
            DROP TABLE IF EXISTS products;
            CREATE TABLE products (
                model TEXT NOT NULL, site_scope TEXT NOT NULL, title TEXT NOT NULL,
                category TEXT NOT NULL, listing_status TEXT NOT NULL,
                concurrent_clients INTEGER, concurrent_clients_raw TEXT,
                max_power_w REAL, max_power_raw TEXT, power_supply TEXT NOT NULL,
                wifi7 INTEGER NOT NULL, mesh INTEGER NOT NULL,
                source_id TEXT NOT NULL, source_url TEXT NOT NULL,
                PRIMARY KEY (model, site_scope)
            );
        """)
        for model, category, clients, us_power, en_power, wifi7, mesh in SPECS:
            supply = "802.3at PoE" if wifi7 else "802.3af PoE"
            for scope, watts in (("US", us_power), ("EN", en_power)):
                title = f"{model} specifications ({scope})"
                body = (
                    f"- Mount: {category}\n- Rated concurrent clients: {clients}\n"
                    f"- Power: {supply}, {watts} W maximum\n"
                    f"- Wi-Fi 7: {'Yes' if wifi7 else 'No'}\n"
                    f"- Mesh: {'Yes' if mesh else 'No'}"
                )
                doc = add_document(
                    documents, f"{model.lower()}-{scope.lower()}-specs", title,
                    body, "specification", scope, model,
                )
                conn.execute(
                    "INSERT INTO products VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (model, scope, title, category, "Sample", clients, str(clients),
                     watts, f"{watts} W", supply, wifi7, mesh, doc["id"], doc["source_url"]),
                )
    add_document(
        documents, "lab360-installation", "LAB360 installation guide",
        "Mount the unit on its bracket with the ports facing down. Leave 10 cm of clearance "
        "below the ports. Use an 802.3at PoE switch and check for a steady green status light.",
        "installation", "GLOBAL", "LAB360", "1.0",
    )
    add_document(
        documents, "lab240-indicator-faq", "LAB240 status light FAQ",
        "A pulsing amber light means the LAB240 is starting. Wait for steady green before "
        "opening the controller. If amber persists, confirm the PoE switch reports stable power.",
        "faq", "GLOBAL", "LAB240", "1.0",
    )
    add_document(
        documents, "lab-controller-guest-wifi", "Lab Controller guest Wi-Fi",
        "In Lab Controller 2.0, open Networks, choose Add network, and enter the guest SSID. "
        "Select the Guest profile, enter VLAN 40, and save. Confirm a test client joins the guest network.",
        "user_guide", "GLOBAL", "Lab Controller", "2.0",
    )
    manifest = {
        "products": PRODUCTS,
        "site_scopes": ["US", "EN"],
        "documents": documents,
    }
    (DATA / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Generated {len(PRODUCTS)} fictional products and {len(documents)} documents.")


if __name__ == "__main__":
    main()
