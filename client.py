from contextlib import asynccontextmanager

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


@asynccontextmanager
async def connect(url, token):
    async with (
        httpx.AsyncClient(
            headers={"Authorization": "Bearer " + token}, trust_env=False, timeout=25
        ) as http,
        streamable_http_client(url + "/mcp", http_client=http) as (
            read,
            write,
            _,
        ),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        yield session
