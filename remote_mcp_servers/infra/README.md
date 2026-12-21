# OpenShift deployment (BC Gov Silver)

Builds and deploys the remote MCP servers and the PostGIS database the BC
Agriculture Calculator needs. Images are built in the **tools** namespace and
tagged `:dev`, `:test` and `:prod`; the **dev**, **test** and **prod** namespaces
deploy their tag, and roll out again whenever it moves.

| Image (tools) | Deployed as | What |
|---|---|---|
| `remote-mcp-servers` | Deployment + Service, port 8004 (no Route) | One process serving the three MCP servers: `/livestock/mcp`, `/fishing-licence/mcp`, `/bc-agriculture-calc/mcp` |
| `bcwatercalc-db` | StatefulSet + headless Service + 20Gi PVC, port 5432 | PostGIS 17-3.5 with the bcwatercalc data, restored from a pg_dump backup on first start |

```
infra/
  tools/              ImageStreams, BuildConfigs, image-puller RoleBinding   -> 1dca6b-tools
  bcwatercalc-db/     Database image: Dockerfile, init scripts, build.sh (the backup is not in git)
  base/               Deployment, StatefulSet, Services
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

Once per namespace, create the database passwords. They are applied only when
the database is first created, so keep them:

```bash
oc -n 1dca6b-dev create secret generic bcwatercalc-db \
  --from-literal=postgres-password="$(openssl rand -hex 24)" \
  --from-literal=awlc-password="$(openssl rand -hex 24)"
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
  "import urllib.request as u; print(u.urlopen('http://localhost:8004/bc-agriculture-calc/health').read().decode())"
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

Re-applying an overlay resets the image field to the tag, which can also roll
the pods out (on the same image).

## Point the FormSupportAgent at it

The agents run in the same namespaces, so the tenant's client profile
(`subAgents[formSupportAgent].config.mcpServers`) points at the Service. List
the servers the tenant should get:

```json
{ "name": "livestock-water-consumption", "url": "http://remote-mcp-servers:8004/livestock/mcp" },
{ "name": "bc-fishing-licence-fee", "url": "http://remote-mcp-servers:8004/fishing-licence/mcp" },
{ "name": "bc-agriculture-calculator", "url": "http://remote-mcp-servers:8004/bc-agriculture-calc/mcp", "requestTimeoutSeconds": 90 }
```

The calculator gets `requestTimeoutSeconds: 90` because a ParcelMap BC lookup
alone can take up to 60 s. The agent images must include the `config.mcpServers`
support (branch dev-AA-showcase-4361).

## Network and security

The MCP servers have **no authentication**, so they have no Route: only pods in
the namespace can reach them. The 1dca6b namespaces' existing namespace-wide
NetworkPolicies (`allow-same-namespace`, `allow-from-openshift-ingress`) let the
agents reach the MCP servers and the MCP servers reach the database; these
manifests add none. Any pod in the namespace can therefore reach the database
too: it needs the password, and `awlc` is read-only.

The BC Agriculture Calculator also needs outbound HTTPS to `openmaps.gov.bc.ca`
(ParcelMap BC).

To try the servers by hand (MCP Inspector, Claude Code, curl), forward the port:

```bash
oc -n 1dca6b-dev port-forward svc/remote-mcp-servers 8004:8004
# then http://localhost:8004/livestock/mcp, /fishing-licence/mcp, /bc-agriculture-calc/mcp
```

An agent outside the cluster would need a Route; give it an
`haproxy.router.openshift.io/ip_allowlist` of the agent's egress IPs (and a
`haproxy.router.openshift.io/timeout` of 120s, since calculations can take up
to ~90 s), or add authentication to the servers first.

## Notes

- Storage: `netapp-block-standard`, 20Gi (the restored database is ~7.1 GB).
- Both images run as OpenShift's arbitrary UID. Tested locally with
  `docker run --user 1000680000:0`: the database initialises, restores and
  serves, and the MCP servers connect as `awlc`.
- The database init scripts (`bcwatercalc-db/init/`) come from the bcwatercalc
  project (`bc-water-calc.src.2026-09-14/db/init`). `03-water-demand.sql`
  creates the `water_demand` functions the MCP server queries.
