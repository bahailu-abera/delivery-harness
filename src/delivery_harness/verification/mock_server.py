import json

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from delivery_harness.verification.mock_world import (
    MockWorld,
)


def create_mock_server(
    world: MockWorld,
) -> FastAPI:

    app = FastAPI()

    @app.get("/mcp")
    async def stream():
        # This mock uses stateless HTTP responses.
        return Response(status_code=405)

    @app.post("/mcp")
    async def mcp(request: Request):

        message = await request.json()

        method = message.get("method")
        request_id = message.get("id")
        params = message.get("params") or {}

        if "id" not in message:
            return Response(status_code=202)

        def success(result):

            return JSONResponse({
                "jsonrpc": "2.0",
                "id": request_id,
                "result": result,
            })

        def error(code, description):

            return JSONResponse({
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {
                    "code": code,
                    "message": description,
                },
            })

        if method == "initialize":

            return success({
                "protocolVersion": params.get(
                    "protocolVersion",
                    "2025-03-26",
                ),
                "capabilities": {
                    "tools": {},
                },
                "serverInfo": {
                    "name": "verification-world",
                    "version": "1.0.0",
                },
            })

        if method == "ping":
            return success({})

        if method == "tools/list":

            return success({
                "tools": list(
                    world.tools.values()
                ),
            })

        if method == "tools/call":

            try:

                result = await world.call(
                    name=params["name"],
                    arguments=params.get(
                        "arguments",
                        {},
                    ),
                )

                return success({
                    "content": [{
                        "type": "text",
                        "text": json.dumps(result),
                    }],
                    "structuredContent": result,
                    "isError": False,
                })

            except Exception:

                return success({
                    "content": [{
                        "type": "text",
                        "text": "Mock tool rejected call",
                    }],
                    "isError": True,
                })

        return error(
            -32601,
            "Method not found",
        )

    return app
