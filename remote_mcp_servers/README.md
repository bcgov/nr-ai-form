# Remote MCP servers

MCP tool sets for the NR AI Form agents, served over **Streamable HTTP** with the
MCP Python SDK 2.x (`mcp==2.3.0`). They replace the in-process tools the
FormSupportAgent used to register, and add the BC Agriculture Calculator.

| Tool set | MCP server | Endpoint |
|---|---|---|
| Livestock water consumption | `livestock-water-consumption` | `/livestock/mcp` |
| Fishing licence fees | `bc-fishing-licence-fee` | `/fishing-licence/mcp` |
| Parcel irrigation water demand ([BC Agriculture Calculator](#bc-agriculture-calculator)) | `bc-agriculture-calculator` | `/bc-agriculture-calc/mcp` |

`GET /health` is the liveness probe. Default port: **8004**.

Livestock and fishing licence tool names, arguments and descriptions are the ones
the agent used in-process, so prompts keep working. Calculator input errors (an
unsupported livestock type, an invalid residency, an unknown crop...) are returned
to the model as tool errors with their message, so it can correct its arguments.

## How it runs

- **One process, one server per tool set.** `app.py` mounts each `MCPServer`
  under its own path and starts their session managers in the app lifespan.
- **Stateless, JSON responses.** No `mcp-session-id`; each request stands alone,
  so any replica can serve it and a restart does not break connected clients.
- **Protocol.** Serves the `initialize` handshake (2024-11-05 to 2025-11-25),
  which the FormSupportAgent's client (agent-framework 1.3.0 on `mcp` 1.x)
  uses, and the stateless 2026-07-28 revision.
- **Bearer-token auth, when configured.** With `MCP_AUTH_TOKENS` set, every
  endpoint but `/health` needs `Authorization: Bearer <token>` (`bearer_auth.py`);
  OpenShift always sets it. Unset, as in the local docker-compose stacks, there
  is no authentication: keep such a server on a private network.
- **Pure calculations, except one.** Livestock and fishing licence use only
  their bundled rate tables. The BC Agriculture Calculator needs a database and
  internet access (see [below](#bc-agriculture-calculator)). `/health` doesn't
  check them, so the other tool sets keep serving when they are down.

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

To deploy on OpenShift (BuildConfigs in the tools namespace, dev/test/prod
deployments and the PostGIS database), see [infra/README.md](infra/README.md).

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

Set `MCP_AUTH_TOKEN` when the servers require a token: the clients send it, and
a check confirms a request without it gets 401.

Each check prints `PASS` or `FAIL`; `run` exits non-zero if any check fails.
The checks cover:

- `/health`.
- A stateless JSON `initialize` on each endpoint.
- Rejection of an unknown `Host` header.
- Every tool's result, checked against the calculators' arithmetic, so updating
  `calc.json` or `rates.json` doesn't break the checks.
- Error messages reaching the client.
- 20 concurrent calls.

The BC Agriculture Calculator checks that need its database and ParcelMap BC are
skipped unless you start the bcwatercalc database and set
`CHECK_BC_AGRICULTURE_DB=1` (e.g. `$env:CHECK_BC_AGRICULTURE_DB = "1"` before
`docker compose run`).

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
claude mcp add --transport http bc-agriculture-calculator http://localhost:8004/bc-agriculture-calc/mcp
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
| `MCP_AUTH_TOKENS` | unset | Comma-separated bearer tokens (32+ characters each, e.g. `openssl rand -hex 32`); every endpoint but `/health` then requires one. Unset: no authentication. Set but empty: the app refuses to start |
| `BCWATERCALC_DB_HOST` / `BCWATERCALC_DB_PORT` | `localhost` / `5432` | BC Agriculture Calculator: the bcwatercalc database. The compose files set `host.docker.internal` |
| `BCWATERCALC_DB_NAME` / `BCWATERCALC_DB_USER` / `BCWATERCALC_DB_PASSWORD` | `bcwatercalc` / `awlc` / `awlc` | Database and its read-only role |
| `BCWATERCALC_DB_STATEMENT_TIMEOUT_MS` | `120000` | Per-query timeout |
| `PARCELMAP_WFS_URL` | `https://openmaps.gov.bc.ca/geo/pub/ows` | ParcelMap BC WFS used for parcel lookups |
| `PARCELMAP_TIMEOUT_S` | `60` | ParcelMap BC request timeout |
| `GEOCODER_API_KEY` | unset | BC Address Geocoder API key, from the [API Services Portal](https://api.gov.bc.ca/devportal/api-directory/273). Needed only to look parcels up by street address; unset, those lookups return a tool error |
| `GEOCODER_URL` | `https://geocoder.api.gov.bc.ca` | BC Address Geocoder base URL, without a path |
| `GEOCODER_TIMEOUT_S` | `15` | Timeout of each geocoder request (an address takes two) |

## BC Agriculture Calculator

Estimates the irrigation water demand of a BC land parcel, as the BC Agriculture
Water Calculator does. It looks the parcel up in ParcelMap BC by PID (or by street
address or a point inside it), then runs the `water_demand` SQL functions in the bcwatercalc
database. Results are modelled irrigation demand, not metered water use.

It was moved here from the bcwatercalc project's `mcp-server` folder
(`bc-water-calc.src.2026-09-14`), where it ran on its own on port 8090. Lookup by
street address was added here. Its settings are now prefixed `BCWATERCALC_DB_*`, because one
process serves every tool set.

| Tool | What it does |
|------|--------------|
| `calculate_parcel_water_demand` | Water demand for a parcel by `pid`, `address` or `longitude`/`latitude`: parcel details, inputs used, totals (m³, litres, US gallons, acre-feet, applied depth, irrigation days, peak flow) and a month-by-month breakdown. Optional: `crop`, `irrigation`, `soil`, `cover_crop`, `months` (e.g. `"Jun-Sep"`), `season_start_day`/`season_end_day`, `year`, `irrigated_area_m2`, `method` (`point` or `weighted`). |
| `lookup_parcel` | Parcel details from ParcelMap BC by `pid`, `address` or `longitude`/`latitude`; `include_geometry` adds the outline as GeoJSON. |
| `list_crop_irrigation_soil_types` | Valid crop, irrigation and soil values with their conversion factors. |

An `address` becomes a PID in two BC Address Geocoder requests: `addresses.json`
gives the site ID, then `parcels/pids/<siteID>.json` (which needs `GEOCODER_API_KEY`)
gives its PIDs. The geocoder always returns its best guess, so an address without a
city, matched only to a street or block, scoring under 80, or tied between
properties is turned down with a message saying what to fix. Results include
`address_match` (the address matched, and how it differs from the one given). When
the address has several parcels the first is used and the rest are in
`other_matching_pids`.

What it needs:

- **The bcwatercalc database**: PostgreSQL with PostGIS, the
  `awdm_water_license_values` climate data and the `water_demand` schema
  (bcwatercalc's `db/init/03-water-demand.sql`). Locally, start it from the
  bcwatercalc project with `docker compose up -d --wait db`. It publishes
  `localhost:5432`, which the compose files here reach as
  `host.docker.internal:5432`.
- **Internet access** to `openmaps.gov.bc.ca`, for parcel lookups, and to
  `geocoder.api.gov.bc.ca`, for street addresses.

`GET /bc-agriculture-calc/health` is its readiness check. It returns 200 when the
database and the `water_demand` schema answer, and 503 with the reason otherwise.
A tool call made while the database is down returns a tool error that names the
problem.

A calculation makes one ParcelMap BC request (plus two geocoder requests for an address) and a few database queries, and
usually answers in a few seconds. The tools are synchronous, so the SDK runs them
in worker threads and they don't hold up the other tool sets.

## Adding a tool set

1. Add a package here with a `calculator.py` (plain functions) and a `server.py`
   that registers them on an `MCPServer`. Raise `ValueError` for bad input and
   wrap calls in `invalid_input_as_tool_error()` so the message reaches the model
   (or raise your own error type and turn it into a `ToolError`, as
   `bc_agriculture_calc/server.py` does).
2. Mount it in `MCP_SERVERS` in `app.py`.
3. Give it to a tenant by adding its `name` and endpoint `url` to the client
   profile's `config.mcpServers`. No agent code changes.
