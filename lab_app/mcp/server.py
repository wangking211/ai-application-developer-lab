"""Optional MCP server exposing read-only course tools and a safe draft action.

Install `mcp` from requirements-mcp.txt. Run over stdio; do not expose this demo
server publicly without authentication, authorization, transport security and audit.
"""
def create_server():
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise RuntimeError("Install MCP SDK: pip install -r requirements-mcp.txt") from exc
    from lab_app.mcp.catalog import search_courses, get_course, request_enrollment
    server=FastMCP("AI Application Developer Lab")
    @server.tool()
    def search_course_catalog(keyword: str = "") -> list[dict]:
        """Search the demo course catalog. Read-only."""
        return search_courses(keyword)
    @server.tool()
    def get_course_detail(course_id: str) -> dict:
        """Get a course detail by its ID. Read-only."""
        return get_course(course_id)
    @server.tool()
    def request_course_enrollment(course_id: str, learner_ref: str) -> dict:
        """Create a review request only; no enrollment or payment is performed."""
        return request_enrollment(course_id,learner_ref)
    return server

if __name__ == "__main__":
    create_server().run(transport="stdio")
