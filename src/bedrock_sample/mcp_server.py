"""Expose documentation tools over STDIO MCP."""

from fastmcp import FastMCP

from . import data
from .knowledge import search_knowledge

server = FastMCP("Sample Product Catalog")
READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}
server.tool(
    name="search_knowledge",
    annotations=READ_ONLY,
    description=(
        "Search Amazon Bedrock Managed Knowledge Base for source passages and evidence IDs. "
        "US or EN scope includes shared GLOBAL documents. Optionally filter by model or document type."
    ),
)(search_knowledge)
server.tool(
    name="query_products",
    annotations=READ_ONLY,
    description=(
        "Filter the fictional US or EN catalog by model, rated clients, power, features, or category. "
        "Returns structured specifications and source_id for each evidence document."
    ),
)(data.query_products)
server.tool(
    name="lookup_product_documents",
    annotations=READ_ONLY,
    description="Find installation guides by model. Pass document.id to read_document.",
)(data.lookup_product_documents)
server.tool(
    name="read_document",
    annotations=READ_ONLY,
    description="Read a sample source by its document ID or source_id.",
)(data.read_document)

if __name__ == "__main__":
    server.run(transport="stdio", show_banner=False)
