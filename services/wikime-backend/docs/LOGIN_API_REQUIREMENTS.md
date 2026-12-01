# Backend Authentication & Login API Specification

> **Service Target:** `wikime-backend` (FastAPI Gateway)  
> **Target Consumer:** `wikime-web` (Presentation Edge)  
> **Status:** Specification Note for Login & Session Management  
> **Document Location:** `wikime-backend/docs/LOGIN_API_REQUIREMENTS.md`

---

## 1. Architectural Role & Responsibilities

In WikiMe, `wikime-backend` acts as the secure entry gateway and identity provider broker:
1. **Credential Validation:** Verifies user email and cryptographic password hash (Argon2id).
2. **Dual-Token Issuance:** 
   - Issues a **short-lived Access JWT** (15-minute validity) returned in the JSON response body for in-memory client storage.
   - Issues a **long-lived Refresh JWT** (7-day validity) transmitted exclusively as a cryptographically signed, `HttpOnly`, `SameSite=Lax` cookie.
3. **Session Revocation & Redis Blacklisting:** Tracks revoked token identifiers (`jti`) upon logout in Redis with automated TTL expiry.
4. **CORS & Cookie Governance:** Configured with `allow_credentials=True` and strict origin whitelisting (`http://localhost:3000`, `http://localhost:9090`).

---

## 2. API Endpoints Required

All authentication endpoints reside under the `/api/v1/auth` prefix.

### 2.1 Authenticate with Email & Password (`POST /api/v1/auth/login`)

- **Access Level:** Public (No authorization header required).
- **Rate Limit:** 5 requests per minute per IP / email (Token Bucket / Sliding Window in Redis).
- **Request Headers:**
  - `Content-Type: application/json`
- **Request Body:**
  ```json
  {
    "email": "user@example.com",
    "password": "SecurePassword123!"
  }
  ```
- **Responses:**
  - **`200 OK` (Authentication Successful):**
    - **Header:** `Set-Cookie: refresh_token=<REFRESH_JWT>; HttpOnly; Secure; SameSite=Lax; Path=/api/v1/auth; Max-Age=604800`
    - **Body:**
      ```json
      {
        "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
        "token_type": "bearer",
        "expires_in": 900,
        "user": {
          "id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
          "email": "user@example.com",
          "display_name": "Man37",
          "avatar_url": null
        },
        "workspace": {
          "id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
          "name": "Personal Workspace",
          "org_id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
          "role": "OWNER"
        }
      }
      ```
  - **`400 Bad Request`:** Missing email or password format (`{"detail": "Invalid email format"}`).
  - **`401 Unauthorized`:** Invalid credentials (`{"detail": "Incorrect email or password", "code": "INVALID_CREDENTIALS"}`).
  - **`429 Too Many Requests`:** Rate limit exceeded (`{"detail": "Too many failed login attempts. Please wait 60 seconds."}`).

---

### 2.2 Silent Token Refresh (`POST /api/v1/auth/refresh`)

- **Access Level:** Public (Validated via incoming HttpOnly cookie).
- **Request Headers:**
  - Carries browser cookie: `Cookie: refresh_token=<REFRESH_JWT>`
- **Processing:**
  - Extracts and decodes `refresh_token` from request cookies.
  - Verifies token signature, expiration (`exp`), and type (`type == "refresh"`).
  - Checks if token JTI exists in Redis revocation set (`token:revoked:{jti}`).
  - Resolves active user from DB (`is_active == True`).
- **Responses:**
  - **`200 OK`:**
    - Optional rotation: sets new `refresh_token` cookie.
    - **Body:**
      ```json
      {
        "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
        "token_type": "bearer",
        "expires_in": 900
      }
      ```
  - **`401 Unauthorized`:** Expired, missing, or revoked refresh token.

---

### 2.3 Logout & Session Termination (`POST /api/v1/auth/logout`)

- **Access Level:** Authenticated or cookie-based.
- **Processing:**
  - Reads `refresh_token` JTI and writes to Redis key `token:revoked:{jti}` with TTL equal to the token's remaining lifetime.
  - Clears browser cookie: `Set-Cookie: refresh_token=; HttpOnly; Max-Age=0; Path=/api/v1/auth`.
- **Responses:**
  - **`200 OK`:**
    ```json
    {
      "status": "logged_out",
      "message": "Session successfully terminated."
    }
    ```

---

### 2.4 Current User & Workspace Context (`GET /api/v1/auth/me`)

- **Access Level:** Protected (Requires `Authorization: Bearer <ACCESS_TOKEN>`).
- **Responses:**
  - **`200 OK`:**
    ```json
    {
      "id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
      "email": "user@example.com",
      "display_name": "Man37",
      "avatar_url": null,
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
  - **`401 Unauthorized`:** Expired or missing Bearer token.

---

## 3. Technology Stack & Algorithm Choices

### 3.1 Password Verification Algorithm: Argon2id
- **Library:** `argon2-cffi` (or `passlib[argon2]`).
- **Algorithm:** **Argon2id (RFC 9106)**.
- **Parameters:**
  - `time_cost = 3` (3 iterations)
  - `memory_cost = 65536` (64 MiB RAM)
  - `parallelism = 4` (4 parallel threads)
  - `hash_len = 32` (256-bit output)
- **Why Argon2id over bcrypt/PBKDF2:**
  - Winner of the Password Hashing Competition (PHC).
  - **Memory-hardness:** Prevents low-cost massive parallel cracking attacks on GPUs and ASICs.
  - **Side-channel immunity:** Argon2id combines Argon2d (data-dependent memory access for maximum GPU resistance) and Argon2i (data-independent memory access for side-channel cache attack mitigation).

### 3.2 Token Signature Algorithm: HMAC-SHA256 (HS256) / Ed25519 (EdDSA)
- **Default for Single Gateway:** `HS256` using 256-bit entropy (`JWT_SECRET_KEY`).
- **Target for Microservice Federation:** `Ed25519` (asymmetric Edwards-curve digital signature).
  - *Why:* The gateway signs tokens using the private key; downstream internal services verify tokens using the cached public key without having access to signing credentials.

### 3.3 Anti-Brute-Force & Throttling: Sliding Window via Redis
- **Implementation:** Redis sorted set (`ZADD` with millisecond timestamp, `ZREMRANGEBYSCORE`, `ZCARD`).
- **Policy:** Max 5 failed logins per 60 seconds per IP + account.
- **Why Sliding Window over Fixed Window:** Fixed windows allow "boundary attacks" where an attacker sends 5 attempts at `00:59` and 5 attempts at `01:00`, doubling the permitted throughput. Sliding window ensures a smooth 60-second moving rate limit.

---

## 4. FastAPI CORS & Cookie Configuration

```python
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://localhost:9090",
        "https://brain.wikime.internal",
    ],
    allow_credentials=True,  # Crucial for HttpOnly cookies!
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["X-Request-Id", "X-Workspace-Id"],
)
```
