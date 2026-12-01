# Backend Authentication Requirements & Implementation Specification

> **Service Target:** `wikime-backend` (FastAPI API Gateway & Broker)  
> **Client Consumer:** `wikime-web` (Presentation Edge)  
> **Status:** Specification Note & Backend Implementation Guide  
> **Document Location:** `docs/BACKEND_AUTH_REQUIREMENTS.md`

---

## 1. Required API Keys, Secrets & Environment Variables

To make the complete WikiMe platform functional (from login to ingestion and conversational AI recall), the following secrets and configuration variables are required:

### 1.1 Authentication & Security Secrets (`wikime-backend`)

| Variable Name | Type | Example / Default | Purpose |
| :--- | :--- | :--- | :--- |
| `JWT_SECRET_KEY` | String (64+ hex) | `openssl rand -hex 32` | Secret key used to sign and verify HMAC-SHA256 access and refresh tokens. |
| `JWT_ALGORITHM` | String | `HS256` (or `RS256` with RSA key pair) | Cryptographic signature algorithm for JWT tokens. |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Integer | `15` | Lifetime of in-memory short-lived access JWT (mitigates XSS impact). |
| `REFRESH_TOKEN_EXPIRE_DAYS` | Integer | `7` (or `30`) | Lifetime of HttpOnly refresh token cookie. |
| `COOKIE_DOMAIN` | String | `localhost` (dev) / `.wikime.internal` (prod) | Domain scope for the HttpOnly refresh token cookie. |
| `COOKIE_SECURE` | Boolean | `false` (dev HTTP) / `true` (prod HTTPS) | Enforces HTTPS-only cookie transmission. |
| `COOKIE_SAMESITE` | String | `lax` | CSRF protection policy for cookie transmission. |

### 1.2 Database & Cache Infrastructure Variables

| Variable Name | Connection Target | Purpose |
| :--- | :--- | :--- |
| `DATABASE_URL` | PostgreSQL (`postgresql+asyncpg://user:pass@localhost:5432/wikime`) | Primary relational persistence for users, credentials, workspaces, and metadata. |
| `REDIS_URL` | Redis (`redis://localhost:6379/0`) | Token rate limiting, token blocklist (revocation), and session turn cache. |
| `QDRANT_URL` / `QDRANT_API_KEY` | Qdrant Vector DB (`http://localhost:6333`) | Vector memory similarity search and storage. |

### 1.3 AI & LLM Inference API Keys (`wikime-ai`)

| Variable Name | Provider | Purpose |
| :--- | :--- | :--- |
| `OPENAI_API_KEY` | OpenAI | Primary fallback for GPT-4o / reasoning models and `text-embedding-3-small`. |
| `GEMINI_API_KEY` | Google AI | Alternative inference model for fast RAG summarization and structuring. |
| `ANTHROPIC_API_KEY` | Anthropic | Alternative reasoning model (Claude Sonnet / Haiku). |
| *Local Fallback* (`OLLAMA_HOST`) | Local (Ollama / vLLM) | Offline / local inference without external API keys. |

---

## 2. PostgreSQL Relational Schemas (DDL)

The backend authentication system requires three foundational relational tables:

```sql
-- 1. Users Table
CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email VARCHAR(255) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    display_name VARCHAR(100) NOT NULL,
    avatar_url VARCHAR(512),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);

-- 2. Workspaces Table (Multi-Tenancy)
CREATE TABLE IF NOT EXISTS workspaces (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id UUID NOT NULL,
    name VARCHAR(100) NOT NULL,
    owner_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 3. Workspace Memberships Table (RBAC)
CREATE TABLE IF NOT EXISTS workspace_members (
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role VARCHAR(20) NOT NULL DEFAULT 'OWNER' CHECK (role IN ('OWNER', 'ADMIN', 'EDITOR', 'VIEWER')),
    joined_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (workspace_id, user_id)
);

-- 4. Refresh Token Revocation Blacklist (Optional if not using Redis)
CREATE TABLE IF NOT EXISTS revoked_tokens (
    token_hash VARCHAR(64) PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at TIMESTAMPTZ NOT NULL
);
```

---

## 3. Backend API Endpoints & Request/Response Contracts

All routes reside under the `/api/v1/auth` prefix in `wikime-backend`.

### 3.1 Register Account (`POST /api/v1/auth/register`)

- **Public endpoint**: No authorization header required.
- **Request Body**:
  ```json
  {
    "email": "user@example.com",
    "password": "SecurePassword123!",
    "display_name": "Man37"
  }
  ```
- **Responses**:
  - `201 Created`:
    - Headers: `Set-Cookie: refresh_token=<JWT>; HttpOnly; Secure; SameSite=Lax; Path=/api/v1/auth; Max-Age=604800`
    - Body:
      ```json
      {
        "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
        "token_type": "bearer",
        "expires_in": 900,
        "user": {
          "id": "98a7f6c2-4091-4e78-9f12-9843a0e1b2c3",
          "email": "user@example.com",
          "display_name": "Man37"
        },
        "workspace": {
          "id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
          "name": "Personal Workspace",
          "org_id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
        }
      }
      ```
  - `400 Bad Request`: Email already registered or invalid input format.

### 3.2 Login with Password (`POST /api/v1/auth/login`)

- **Public endpoint**: No authorization header required.
- **Request Body**:
  ```json
  {
    "email": "user@example.com",
    "password": "SecurePassword123!"
  }
  ```
- **Responses**:
  - `200 OK`:
    - Headers: `Set-Cookie: refresh_token=<JWT>; HttpOnly; Secure; SameSite=Lax; Path=/api/v1/auth; Max-Age=604800`
    - Body: (Identical to `TokenResponse` with `access_token`, `user`, and `workspace`).
  - `401 Unauthorized`: Invalid email or password (`{"detail": "Incorrect email or password", "code": "INVALID_CREDENTIALS"}`).
  - `429 Too Many Requests`: Brute-force rate limit triggered (5 attempts per minute).

### 3.3 Silent Token Refresh (`POST /api/v1/auth/refresh`)

- **Credentials**: Reads the `refresh_token` from incoming HTTP cookies.
- **Responses**:
  - `200 OK`:
    - Headers (Optional rotation): `Set-Cookie: refresh_token=<NEW_REFRESH_JWT>; HttpOnly; Secure; SameSite=Lax; Path=/api/v1/auth`
    - Body:
      ```json
      {
        "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
        "token_type": "bearer",
        "expires_in": 900
      }
      ```
  - `401 Unauthorized`: Missing, expired, or revoked refresh cookie.

### 3.4 Logout & Session Revocation (`POST /api/v1/auth/logout`)

- **Request**: Accepts incoming `refresh_token` cookie and/or `Authorization: Bearer <token>`.
- **Action**:
  - Adds token JTI to Redis revocation set (`token:revoked:{jti}` with TTL).
  - Clears the refresh token cookie: `Set-Cookie: refresh_token=; HttpOnly; Max-Age=0; Path=/api/v1/auth`.
- **Responses**:
  - `200 OK`: `{"status": "logged_out", "message": "Session successfully terminated."}`

### 3.5 Current User Profile & Context (`GET /api/v1/auth/me`)

- **Protected endpoint**: Requires `Authorization: Bearer <access_token>`.
- **Responses**:
  - `200 OK`:
    ```json
    {
      "id": "98a7f6c2-4091-4e78-9f12-9843a0e1b2c3",
      "email": "user@example.com",
      "display_name": "Man37",
      "default_workspace_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
      "org_id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
      "workspaces": [
        {
          "id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
          "name": "Personal Workspace",
          "role": "OWNER"
        }
      ]
    }
    ```
  - `401 Unauthorized`: Token missing, expired, or invalid.

---

## 4. FastAPI Implementation Architecture

### 4.1 Dependency Stack
In `wikime-backend/pyproject.toml` or `requirements.txt`:
```toml
dependencies = [
    "fastapi>=0.115.0",
    "uvicorn[standard]>=0.32.0",
    "pydantic[email]>=2.9.0",
    "pyjwt>=2.9.0",
    "passlib[bcrypt]>=1.7.4",
    "asyncpg>=0.30.0",
    "sqlalchemy[asyncio]>=2.0.35",
    "redis>=5.1.0"
]
```

### 4.2 JWT Claims Specification

```json
{
  "sub": "98a7f6c2-4091-4e78-9f12-9843a0e1b2c3",
  "email": "user@example.com",
  "display_name": "Man37",
  "workspace_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
  "org_id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
  "roles": ["OWNER"],
  "type": "access",
  "iat": 1795435000,
  "exp": 1795435900,
  "jti": "550e8400-e29b-41d4-a716-446655440000"
}
```

### 4.3 Security & CORS Headers Middleware
The FastAPI app must allow credentials from the frontend origin:
```python
from fastapi.middleware.cors import CORSMiddleware

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://localhost:9090", "https://brain.wikime.internal"],
    allow_credentials=True, # Critical for HttpOnly cookies!
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["X-Request-Id", "X-Workspace-Id"]
)
```

---

## 5. Summary Flow: Frontend ⇄ FastAPI Backend Auth Handshake

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant Web as wikime-web (LoginForm)
    participant Store as authStore (Zustand In-Memory)
    participant API as FastAPI Gateway (:8000)
    participant DB as PostgreSQL (Users Table)

    User->>Web: Submits email + password
    Web->>API: POST /api/v1/auth/login {email, password}
    API->>DB: Query user by email
    DB-->>API: Return user record + password_hash
    API->>API: Verify password with bcrypt.verify()
    alt Password Invalid
        API-->>Web: 401 Unauthorized {"detail": "Incorrect email or password"}
        Web-->>User: Displays error banner
    else Password Valid
        API->>API: Generate Access JWT (15 min) & Refresh JWT (7 days)
        API-->>Web: 200 OK + Set-Cookie: refresh_token (HttpOnly) + {access_token, user, workspace}
        Web->>Store: setAuth(access_token, user, workspace)
        Note over Store: access_token stored strictly in memory<br/>session_id saved in sessionStorage
        Web->>Web: router.push('/chat')
    end

    opt Transparent Refresh on 401
        Web->>API: GET /api/v1/conflicts (Authorization: Bearer <expired>)
        API-->>Web: 401 Unauthorized
        Web->>API: POST /api/v1/auth/refresh (Transmits HttpOnly Cookie)
        API-->>Web: 200 OK {access_token: "new_token"}
        Web->>Store: updateAccessToken("new_token")
        Web->>API: Retries GET /api/v1/conflicts (Success)
    end
```
