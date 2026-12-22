# OpenShift deployment (BC Gov Silver)

Builds and deploys the remote MCP servers and the PostGIS database the BC
Agriculture Calculator needs. Images are built in the **tools** namespace and
tagged `:dev`, `:test` and `:prod`; the **dev**, **test** and **prod** namespaces
deploy their tag, and roll out again whenever it moves.

| Image (tools) | Deployed as | What |
|---|---|---|
| `remote-mcp-servers` | Deployment + Service, port 8004; Route in dev |  One process serving the three MCP servers: `/livestock/mcp`, `/fishing-licence/mcp`, `/bc-agriculture-calc/mcp` |
| `bcwatercalc-db` | StatefulSet + headless Service + 20Gi PVC, port 5432 | PostGIS 17-3.5 with the bcwatercalc data, restored from a pg_dump backup on first start |

```
infra/
  tools/              ImageStreams, BuildConfigs, image-puller RoleBinding   -> 1dca6b-tools
  bcwatercalc-db/     Database image: Dockerfile, init scripts, build.sh (the backup is not in git)
  base/               Deployment, StatefulSet, Services
  route/              Public Route (bearer token required); dev lists it in its resources
  overlays/dev|test|prod/   Namespace, image tag, replicas (prod: 2)
                            -> 1dca6b-dev, 1dca6b-test, 1dca6b-prod
```

Plain manifests applied with `oc apply -k`, which has kustomize built in. The
namespaces (license plate `1dca6b`) are set in each `kustomization.yaml`.

## 1. Build the images (tools namespace)

```bash
oc login --server=https://api.silver.devops.gov.bc.ca:6443 ...
oc apply -k remote_mcp_servers/infra/tools

# MCP servers, from git (master); --commit=<branch or sha> builds another ref.
oc start-build remote-mcp-servers -n 1dca6b-tools --follow

# Database: uploads the Dockerfile, init scripts and the ~1 GB backup.
remote_mcp_servers/infra/bcwatercalc-db/build.sh 1dca6b-tools /path/to/bcwatercalc_postgres11.7_2026.09.15.backup
```

Both builds write the `:dev` tag. The base images (`python:3.13-slim`,
`postgis/postgis:17-3.5`) come from Docker Hub; if builds hit its pull rate
limit, point `dockerStrategy.from` at the Artifactory Docker Hub proxy.

## 2. Deploy an environment

Once per namespace, create two Secrets. The pods don't start without them.

```bash
# Database passwords: applied only when the database is first created, so keep them.
oc -n 1dca6b-dev create secret generic bcwatercalc-db \
  --from-literal=postgres-password="$(openssl rand -hex 24)" \
  --from-literal=awlc-password="$(openssl rand -hex 24)"

# Bearer token(s) the MCP servers accept: see "Authentication" below.
oc -n 1dca6b-dev create secret generic remote-mcp-servers-auth \
  --from-literal=tokens="$(openssl rand -hex 32)"
```

To look parcels up by street address, also create the optional `bc-geocoder`
Secret with a BC Address Geocoder API key (from the
[API Services Portal](https://api.gov.bc.ca/devportal/api-directory/273)). Without
it the pods start and every other lookup works. If you add or change it later, run
`oc -n 1dca6b-dev rollout restart deploy/remote-mcp-servers`.

```bash
oc -n 1dca6b-dev create secret generic bc-geocoder --from-literal=api-key="<your API key>"
```

Then:

```bash
oc apply -k remote_mcp_servers/infra/overlays/dev
oc -n 1dca6b-dev logs -f statefulset/bcwatercalc-db    # first start: restore (~2 min in dev)
```

Build both images before the first apply. If the database pod started before
`bcwatercalc-db:<env>` existed, it stays in `ImagePullBackOff` even after the
image arrives (a StatefulSet does not replace a pod that never became ready):
`oc -n 1dca6b-dev delete pod bcwatercalc-db-0` recreates it on the image.

The MCP servers start right away; livestock and fishing licence work while the
database restores, and the BC Agriculture Calculator's tools return a "cannot
connect" error until it has finished. Check it:

```bash
oc -n 1dca6b-dev exec deploy/remote-mcp-servers -- python -c \
  "import os, urllib.request as u; print(u.urlopen(u.Request('http://localhost:8004/bc-agriculture-calc/health', headers={'Authorization': 'Bearer ' + os.environ['MCP_AUTH_TOKENS'].split(',')[0]})).read().decode())"
# {"status":"ok","database":"ok"}
```

If the first start is interrupted before "Restore complete." appears in the log,
the data directory is half-restored. Restore again from scratch:

```bash
oc -n 1dca6b-dev scale statefulset/bcwatercalc-db --replicas=0
oc -n 1dca6b-dev delete pvc data-bcwatercalc-db-0
oc -n 1dca6b-dev scale statefulset/bcwatercalc-db --replicas=1
```

Do the same to load a newer backup: rebuild the image, then reset the PVC. The
data is read-only reference data that the image can always restore, so the PVC
needs no backups.

## 3. Promote

Move the tag; the target namespace rolls out by itself (`image.openshift.io/triggers`):

```bash
oc -n 1dca6b-tools tag remote-mcp-servers:dev remote-mcp-servers:test
oc -n 1dca6b-tools tag bcwatercalc-db:dev bcwatercalc-db:test
# later: :test -> :prod
```

Re-applying an overlay resets each image field from the digest the trigger wrote
back to the tag, which rolls the pods out again on the same image, the database
included (a restart of a few seconds; its data stays on the PVC). To change only
the MCP servers, apply with `-l app.kubernetes.io/name=remote-mcp-servers`.

## Point the FormSupportAgent at it

In the tenant's client profile **in Cosmos DB**
(`subAgents[formSupportAgent].config.mcpServers`), list the servers the tenant
should get, each with `authToken`: the bearer token itself. The agent reads the
token only from the profile, never from its environment.

Agents in the same namespace use the Service:

```json
{ "name": "livestock-water-consumption", "url": "http://remote-mcp-servers:8004/livestock/mcp", "authToken": "<token>" },
{ "name": "bc-fishing-licence-fee", "url": "http://remote-mcp-servers:8004/fishing-licence/mcp", "authToken": "<token>" },
{ "name": "bc-agriculture-calculator", "url": "http://remote-mcp-servers:8004/bc-agriculture-calc/mcp", "authToken": "<token>", "requestTimeoutSeconds": 90 }
```

Agents outside the cluster (e.g. the FormSupportAgent on Azure) use the route,
in dev `https://remote-mcp-servers-1dca6b-dev.apps.silver.devops.gov.bc.ca/...`
(`/livestock/mcp`, `/fishing-licence/mcp`, `/bc-agriculture-calc/mcp`), with
the same `authToken`.

**The token is a secret.** Set it only in the profile documents in Cosmos DB
(e.g. in the Data Explorer, or by upserting a profile file kept outside git).
Never put it in `agentic_ai_backend/clientprofiles/seed/` or `prod/`: those
files are in git, and the prod deploy applies `prod/` to Cosmos. Anyone who can
read the Cosmos container can read the token, and it travels with the tenant
settings from api-backend through the orchestrator to the agent.

The calculator gets `requestTimeoutSeconds: 90` because a ParcelMap BC lookup
alone can take up to 60 s. The agent images must include `config.mcpServers`
and `authToken` support (branch dev-AA-showcase-4361).

## Authentication

Every MCP endpoint requires `Authorization: Bearer <token>`; only `/health`
(the liveness probe) is open. A token is a random shared secret identifying the
calling service, not a user. The servers read the accepted tokens from the
`remote-mcp-servers-auth` Secret (`tokens`, comma-separated) as
`MCP_AUTH_TOKENS`; see `../bearer_auth.py`.

Read the token, to give it to an agent:

```bash
oc -n 1dca6b-dev get secret remote-mcp-servers-auth -o jsonpath='{.data.tokens}' | base64 -d
```

Rotate without downtime:

1. Add a new token next to the old one, then restart the servers:
   `oc -n 1dca6b-dev patch secret remote-mcp-servers-auth --type=merge -p "{\"stringData\":{\"tokens\":\"<old>,$(openssl rand -hex 32)\"}}"`
   and `oc -n 1dca6b-dev rollout restart deploy/remote-mcp-servers`.
2. Put the new token in every tenant profile in Cosmos DB that uses these servers.
3. Set `tokens` to the new token alone and restart the servers again.

## Route and network

`route/` adds a public Route (`https://remote-mcp-servers-<namespace>.apps.silver.devops.gov.bc.ca`,
TLS at the router, HTTP redirected, 120 s timeout for slow calculations). Only
dev lists it; an environment whose agents call from outside the cluster adds
`- ../../route` to its overlay's resources. The token protects it; to also limit
callers by source IP, add `haproxy.router.openshift.io/ip_allowlist` to it.

The 1dca6b namespaces' existing namespace-wide NetworkPolicies
(`allow-same-namespace`, `allow-from-openshift-ingress`) let the router and the
agents reach the MCP servers and the MCP servers reach the database; these
manifests add none. Any pod in the namespace can therefore reach the database
too: it needs the password, and `awlc` is read-only.

The BC Agriculture Calculator also needs outbound HTTPS to `openmaps.gov.bc.ca`
(ParcelMap BC) and the BC Address Geocoder: `geocodertst.api.gov.bc.ca` in
dev and test, `geocoder.api.gov.bc.ca` in prod (`GEOCODER_URL`). The API key in each
namespace's `bc-geocoder` Secret must be valid for that environment's geocoder.

To try the servers by hand (MCP Inspector, Claude Code, curl), use the route,
or forward the port, and send the token:

```bash
oc -n 1dca6b-dev port-forward svc/remote-mcp-servers 8004:8004
# then http://localhost:8004/livestock/mcp, /fishing-licence/mcp, /bc-agriculture-calc/mcp
```

The endpoint tests run against the route too:

```bash
export MCP_AUTH_TOKEN="$(oc -n 1dca6b-dev get secret remote-mcp-servers-auth -o jsonpath='{.data.tokens}' | base64 -d | cut -d, -f1)"
export REMOTE_MCP_SERVERS_URL=https://remote-mcp-servers-1dca6b-dev.apps.silver.devops.gov.bc.ca CHECK_BC_AGRICULTURE_DB=1
cd remote_mcp_servers && MCP_CLIENT=mcp-latest uv run python endpoint_tests/endpoint_tests.py
```

## Notes

- Storage: `netapp-block-standard`, 20Gi (the restored database is ~7.1 GB).
- Both images run as OpenShift's arbitrary UID. Tested locally with
  `docker run --user 1000680000:0`: the database initialises, restores and
  serves, and the MCP servers connect as `awlc`.
- The database init scripts (`bcwatercalc-db/init/`) come from the bcwatercalc
  project (`bc-water-calc.src.2026-09-14/db/init`). `03-water-demand.sql`
  creates the `water_demand` functions the MCP server queries.
