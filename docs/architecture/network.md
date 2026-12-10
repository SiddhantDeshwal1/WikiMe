# Network & Security Topology

WikiMe isolates public internet ingress from internal application and database traffic across three layers: OCI Virtual Cloud Network (`alpha-vcn-01`), host `firewalld` + Caddy reverse proxy on `alpha-home-01`, and the rootless Podman `wikime-net` bridge.

## 1. OCI VCN Architecture (`alpha-vcn-01`)

| Resource | Role |
| :--- | :--- |
| `alpha-vcn-01` | Primary Virtual Cloud Network (`ap-mumbai-1`) |
| `alpha-subnet-public-01` | Public subnet hosting `alpha-home-01` (HTTPS/HTTP/SSH ingress via `alpha-igw-01`) |
| `alpha-subnet-private-01` | Private subnet reserved for future internal compute and database nodes (`alpha-infra-02`, `alpha-db-01`) with no public IP assignment |
| `alpha-igw-01` | Internet Gateway attached to `alpha-vcn-01` for `alpha-subnet-public-01` |
| `alpha-nat-01` | NAT Gateway providing outbound-only internet egress for `alpha-subnet-private-01` |

### Route Tables

- **Public Route Table (`alpha-subnet-public-01`)**: Routes `0.0.0.0/0` to `alpha-igw-01` for bidirectional public traffic to the Caddy edge and outbound GHCR/OCI/NVIDIA API requests.
- **Private Route Table (`alpha-subnet-private-01`)**: Routes `0.0.0.0/0` to `alpha-nat-01` so private instances can pull packages/images or reach regional services without exposing public IPs.

### Security Lists & Network Security Groups (NSGs)

- **Public Subnet Security List / NSG**: Must permit stateful ingress matching the host firewall:
  - `22/tcp` (SSH administrative access)
  - `80/tcp` (HTTP -> HTTPS redirect and ACME HTTP-01 challenges)
  - `443/tcp` (HTTPS TLS)
  - `443/udp` (HTTP/3 QUIC)
- **`alpha-nsg-db-01`**: Dedicated NSG for private database tier isolation (`alpha-db-01`), restricting PostgreSQL (`5432/tcp`) and future datastore ports strictly to authorized application subnet/NSG sources with zero public internet ingress.

## 2. Host Firewall (`firewalld`)

Managed by `infra/ansible/playbooks/bootstrap.yml` using variables in `infra/ansible/group_vars/all/main.yml`:

| Rule | Protocol / Port | Purpose |
| :--- | :--- | :--- |
| `ssh` service | `22/tcp` | Key-only SSH administration (`PasswordAuthentication no`, `PermitRootLogin no`) |
| `http` service | `80/tcp` | Caddy HTTP redirect / ACME verification |
| `https` service | `443/tcp` | Caddy HTTPS TLS termination |
| Explicit port | `443/udp` | Caddy HTTP/3 (QUIC) |

`bootstrap.yml` explicitly reminds operators that OCI VCN Security List / NSG ingress rules must mirror `22/tcp`, `80/tcp`, `443/tcp`, and `443/udp`.

## 3. Caddy TLS Termination & Loopback Routing

System **Caddy** (configured via `infra/ansible/playbooks/templates/Caddyfile.j2` to `/etc/caddy/Caddyfile`) is the only process listening on public web ports on `alpha-home-01`:

- **Site**: `wikime.dev` (`{{ wikime_domain }}`) with `encode zstd gzip`, JSON access logs at `/var/log/caddy/wikime-access.log` (rotated via `/etc/logrotate.d/caddy`), and drop-in support via `import /etc/caddy/conf.d/*.caddy`.
- **Security Headers**: `Strict-Transport-Security` (`max-age=31536000; includeSubDomains; preload`), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy: camera=(), microphone=(), geolocation=()`, and `-Server`.
- **Upload & SSE Streaming**: Permits multipart uploads up to the `25 MiB` total request envelope (plus multipart overhead) and flushes `text/event-stream` responses on `/api/v1/chat` without response buffering.
- **SELinux**: `bootstrap.yml` enables `httpd_can_network_connect` (`setsebool -P httpd_can_network_connect 1`) so Caddy can proxy to local loopback ports on Oracle Linux 9.

### Upstream Routing Table

| Incoming Path | Upstream Loopback Target | Container Target | Purpose |
| :--- | :--- | :--- | :--- |
| `/healthz` | `127.0.0.1:8100` | `wikime-backend:8000` | FastAPI & PostgreSQL health probe |
| `/api/v1/*` | `127.0.0.1:8100` | `wikime-backend:8000` | REST API, multipart uploads, auth cookies/OAuth callbacks, SSE streams |
| All other paths (`handle`) | `127.0.0.1:3001` | `wikime-web:3000` | Next.js SSR and web assets |

## 4. Internal `wikime-net` Container Bridge Isolation

All production containers run under rootless Podman (`wikime-deploy`) on the internal bridge network `wikime-net`:

```text
Internet
  │  TCP 80/443, UDP 443
  ▼
Caddy (Host System Service)
  ├── /healthz, /api/v1/* ──▶ 127.0.0.1:8100 ──▶ wikime-backend:8000 ──┐
  └── /*                  ──▶ 127.0.0.1:3001 ──▶ wikime-web:3000     ──┼──▶ wikime-net (Podman bridge)
                                                                       │      ├── wikime-ai:8080 (unpublished, X-Internal-Service-Token)
                                                                       │      ├── wikime-knowledge-worker (unpublished, mounts wikime_uploads_data)
                                                                       │      ├── wikime-outbox-worker (unpublished)
                                                                       │      ├── wikime-postgres:5432 (unpublished)
                                                                       │      ├── wikime-qdrant:6333 (unpublished, QDRANT_API_KEY)
                                                                       │      └── wikime-db-migrate (one-shot, unpublished)
```

- **Datastore & Internal AI Isolation**: `wikime-postgres`, `wikime-qdrant`, and `wikime-ai` attach exclusively to `wikime-net` and publish **no host ports** (`-p` is omitted). They are unreachable from the public internet and from host loopback.
- **Internal Service Token (`AI_INTERNAL_TOKEN`)**: All `/internal/v1/*` calls from `wikime-backend` and `wikime-knowledge-worker` to `wikime-ai:8080` require the `X-Internal-Service-Token` header.
- **Private Upload Volume (`wikime_uploads_data`)**: Mounted strictly inside `wikime-backend` and `wikime-knowledge-worker` (never served directly by Caddy or `wikime-web`). Authenticated source downloads stream through `wikime-backend` with `Content-Disposition: attachment` and `X-Content-Type-Options: nosniff`.
- **Loopback-Only Service Bindings**: `wikime-backend` (`127.0.0.1:8100:8000`) and `wikime-web` (`127.0.0.1:3001:3000`) bind strictly to `127.0.0.1` so external traffic must traverse Caddy.
- **Candidate Health-Gate Ports**: During deployments, `infra/scripts/deploy.sh` launches temporary candidate containers on `127.0.0.1:18100` (backend) and `127.0.0.1:13001` (web) for loopback health probes before replacing the active pair.
- **Local Development Contrast**: `docker-compose.yml` uses a local `wikime-network` bridge and exposes local ports (`5432`, `6333`, `8080`, `8000`, `3000`) on the developer machine; production never publishes datastore or internal AI ports.
