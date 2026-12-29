"""MCP stdio client demo. Requires the optional MCP SDK."""
import asyncio
import sys
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main():
    root=Path(__file__).resolve().parents[2]
    params=StdioServerParameters(command=sys.executable,
        args=["-m","lab_app.mcp.server"],cwd=str(root))
    async with stdio_client(params) as (read_stream,write_stream):
        async with ClientSession(read_stream,write_stream) as session:
            await session.initialize()
            tools=await session.list_tools()
            print("Available MCP tools:",[tool.name for tool in tools.tools])
            result=await session.call_tool("search_course_catalog",{"keyword":"RAG"})
            print("Tool result:",result)

if __name__ == "__main__": asyncio.run(main())
