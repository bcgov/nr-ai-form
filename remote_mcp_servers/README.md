# Remote MCP servers

MCP tool sets for the NR AI Form agents, served over **Streamable HTTP** with the
MCP Python SDK 2.x (`mcp==2.3.0`). They replace the in-process tools the
FormSupportAgent used to register.

| Tool set | MCP server | Endpoint |
|---|---|---|
| Livestock water consumption | `livestock-water-consumption` | `/livestock/mcp` |
| Fishing licence fees | `bc-fishing-licence-fee` | `/fishing-licence/mcp` |

`GET /health` is the liveness probe. Default port: **8004**.

Tool names, arguments and descriptions are the ones the agent used in-process,
so prompts keep working. Calculator input errors (an unsupported livestock type,
an invalid residency...) are returned to the model as tool errors with their
message, so it can correct its arguments.

## How it runs

- **One process, one server per tool set.** `app.py` mounts each `MCPServer`
  under its own path and starts their session managers in the app lifespan.
- **Stateless, JSON responses.** No `mcp-session-id`; each request stands alone,
  so any replica can serve it and a restart does not break connected clients.
- **Protocol.** Serves the `initialize` handshake (2024-11-05 to 2025-11-25),
  which the FormSupportAgent's client (agent-framework 1.3.0 on `mcp` 1.x)
  uses, and the stateless 2026-07-28 revision.
- **No auth.** Expose it on private networking only (internal ingress), like the
  agents themselves.

## Run

```powershell
uv sync
uv run python app.py           # http://127.0.0.1:8004
uv run pytest                  # tests
```

The FormSupportAgent finds the servers in each tenant's client profile:
`subAgents[formSupportAgent].config.mcpServers` lists a `name` and the full endpoint
`url` of every server whose tools the tenant gets, e.g.
`{"name": "livestock-water-consumption", "url": "http://remote-mcp-servers:8004/livestock/mcp"}`
(see `agentic_ai_backend/agents/formsupportagent/FORM_AGENT_GUIDE.md`). To run them with the
whole agent stack, use `agentic_ai_backend/docker-compose.yaml`, whose seed profiles point
at `http://remote-mcp-servers:8004`.

## Test the endpoints with Docker Compose

`docker-compose.yaml` here runs the servers on their own, plus one-shot endpoint
tests (`endpoint_tests/`) that call every tool over Streamable HTTP. There are
two test clients:

- `test-agent-client`: agent-framework-core 1.3.0 on `mcp` 1.27, configured as
  the FormSupportAgent configures it. This is the production path.
- `test-latest-client`: the MCP Python SDK 2.3.0 client.

```powershell
docker compose run --rm --build test-agent-client    # starts the servers, waits until healthy, runs the tests
docker compose run --rm --build test-latest-client
docker compose up --build remote-mcp-servers         # servers only, for curl / MCP Inspector / Postman
docker compose --profile test up --build             # servers + both test runs, logs interleaved
docker compose down
```

Each check prints `PASS` or `FAIL`; `run` exits non-zero if any check fails.
The checks cover:

- `/health`.
- A stateless JSON `initialize` on each endpoint.
- Rejection of an unknown `Host` header.
- Every tool's result, checked against the calculators' arithmetic, so updating
  `calc.json` or `rates.json` doesn't break the checks.
- Error messages reaching the client.
- 20 concurrent calls.

Set `REMOTE_MCP_SERVERS_PORT` to publish on a host port other than 8004.

To run the tests against servers running elsewhere (e.g. a deployed environment
reachable from your machine), skip the local server and point the client at them:

```powershell
docker compose run --rm --no-deps -e REMOTE_MCP_SERVERS_URL=https://<host> test-agent-client
```

## Test live by hand

Start the servers (`docker compose up --build remote-mcp-servers` or
`uv run python app.py`), then use any of these.

**MCP Inspector** (browser UI): `npx @modelcontextprotocol/inspector`, then
Transport **Streamable HTTP**, URL `http://localhost:8004/livestock/mcp` (or
`/fishing-licence/mcp`), Connection Type **Via Proxy**. *Direct* does not work:
the server rejects browser `Origin` headers (403) and sends no CORS headers.

**Claude Code** (an LLM picks the tools, as the agent's model does):

```powershell
claude mcp add --transport http livestock http://localhost:8004/livestock/mcp
claude mcp add --transport http fishing-licence http://localhost:8004/fishing-licence/mcp
```

**PowerShell** (stateless, so a single `tools/list` or `tools/call` POST works
without an `initialize` first):

```powershell
$headers = @{ "Accept" = "application/json, text/event-stream"; "MCP-Protocol-Version" = "2025-11-25" }
$body = @{ jsonrpc = "2.0"; id = 1; method = "tools/call"; params = @{
    name = "calculate_fishing_licence_fee"
    arguments = @{ residency = "non-resident"; duration = "eight-day"; surcharges = @("salmon", "sturgeon"); classified_waters = $true; classified_waters_days = 3 }
} } | ConvertTo-Json -Depth 5
$r = Invoke-RestMethod -Method Post -Uri http://localhost:8004/fishing-licence/mcp -Headers $headers -ContentType "application/json" -Body $body
$r.result.isError; $r.result.content[0].text      # False, total 246.89
```

**curl**:

```bash
curl -s -X POST http://localhost:8004/livestock/mcp \
  -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
  -H "mcp-protocol-version: 2025-11-25" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"calculate_livestock_water_consumption_days","arguments":{"livestock_type":"beef","livestock_count":10,"days":30}}}'
```

Use `curl.exe` in Windows PowerShell 5.1, where `curl` is an alias for
`Invoke-WebRequest`.

## Configuration

| Variable | Default | |
|---|---|---|
| `HOST` | `127.0.0.1` (`0.0.0.0` in the image) | Bind address |
| `PORT` | `8004` | |
| `LOG_LEVEL` | `info` | uvicorn log level |
| `MCP_ALLOWED_HOSTS` | unset | Comma-separated Host allowlist (DNS rebinding protection). Unset: on for loopback binds, off for `0.0.0.0` |

## Adding a tool set

1. Add a package here with a `calculator.py` (plain functions) and a `server.py`
   that registers them on an `MCPServer`. Raise `ValueError` for bad input and
   wrap calls in `invalid_input_as_tool_error()` so the message reaches the model.
2. Mount it in `MCP_SERVERS` in `app.py`.
3. Give it to a tenant by adding its `name` and endpoint `url` to the client
   profile's `config.mcpServers`. No agent code changes.
