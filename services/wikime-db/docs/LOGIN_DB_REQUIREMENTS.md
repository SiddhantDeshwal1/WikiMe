# Database Architecture & Persistence Specification for Authentication

> **Service Target:** `wikime-db` (PostgreSQL & Redis Data Layer)  
> **Target Consumer:** `wikime-backend` & Authentication Gateway  
> **Status:** Specification Note for Database Authentication Schemas & Indexes  
> **Document Location:** `wikime-db/docs/LOGIN_DB_REQUIREMENTS.md`

---

## 1. Relational Persistence (PostgreSQL)

To support secure user authentication, workspace tenancy, and RBAC, PostgreSQL must maintain four relational entities:

```mermaid
erDiagram
    ORGANIZATIONS ||--o{ WORKSPACES : owns
    WORKSPACES ||--o{ WORKSPACE_MEMBERS : contains
    USERS ||--o{ WORKSPACE_MEMBERS : belongs_to
    USERS ||--o{ REVOKED_TOKENS : revokes

    ORGANIZATIONS {
        uuid id PK
        varchar name
        varchar slug UK
        timestamptz created_at
    }

    WORKSPACES {
        uuid id PK
        uuid org_id FK
        varchar name
        varchar slug
        timestamptz created_at
    }

    USERS {
        uuid id PK
        varchar email UK
        varchar password_hash
        varchar full_name
        boolean is_active
        timestamptz created_at
    }

    WORKSPACE_MEMBERS {
        uuid id PK
        uuid workspace_id FK
        uuid user_id FK
        workspace_role role
        timestamptz created_at
    }
```

---

## 2. PostgreSQL DDL Schema

```sql
-- Enable necessary extensions
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- 1. Organizations (Top-level Tenant)
CREATE TABLE IF NOT EXISTS organizations (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name VARCHAR(255) NOT NULL,
    slug VARCHAR(100) NOT NULL UNIQUE,
    billing_tier VARCHAR(50) NOT NULL DEFAULT 'FREE',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. Workspaces (Collaboration Boundary)
CREATE TABLE IF NOT EXISTS workspaces (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name VARCHAR(255) NOT NULL,
    slug VARCHAR(100) NOT NULL,
    settings JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_org_workspace_slug UNIQUE (org_id, slug)
);

-- 3. Users (Identity & Credentials)
CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    email VARCHAR(320) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    full_name VARCHAR(255) NOT NULL,
    avatar_url TEXT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 4. Workspace Memberships (Role-Based Access Control)
CREATE TYPE workspace_role AS ENUM ('OWNER', 'ADMIN', 'EDITOR', 'VIEWER');

CREATE TABLE IF NOT EXISTS workspace_members (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role workspace_role NOT NULL DEFAULT 'VIEWER',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_workspace_member UNIQUE (workspace_id, user_id)
);
```

---

## 3. High-Performance Indexing Strategy

To guarantee sub-5ms login verification queries:

```sql
-- Sub-millisecond lookup on login credential check
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_lower 
ON users (LOWER(email));

-- Fast join resolution for user workspace permissions
CREATE INDEX IF NOT EXISTS idx_workspace_members_user_id 
ON workspace_members (user_id);

CREATE INDEX IF NOT EXISTS idx_workspace_members_composite 
ON workspace_members (user_id, workspace_id);
```

---

## 4. Query Specification for Login Authentication

During `POST /api/v1/auth/login`, the backend executes the following optimized query:

```sql
SELECT 
    u.id AS user_id,
    u.email,
    u.password_hash,
    u.full_name,
    u.avatar_url,
    u.is_active,
    w.id AS default_workspace_id,
    w.name AS default_workspace_name,
    w.org_id,
    wm.role AS workspace_role
FROM users u
LEFT JOIN workspace_members wm ON wm.user_id = u.id AND wm.role = 'OWNER'
LEFT JOIN workspaces w ON w.id = wm.workspace_id
WHERE LOWER(u.email) = LOWER(:email)
LIMIT 1;
```

---

## 5. Redis Session & Revocation Cache Specification

Redis operates as an ephemeral in-memory cache for token validity and rate-limiting:

| Key Structure | Data Type | TTL | Purpose |
| :--- | :--- | :--- | :--- |
| `token:revoked:{jti}` | `STRING` (`"revoked"`) | Match token expiration (e.g., 7 days) | Instantly invalidates a refresh token upon logout. Checked before issuing new access tokens. |
| `login:attempts:{ip}:{email_hash}` | `ZSET` (Sliding timestamps) | 60 seconds | Enforces maximum 5 login attempts per minute. |
| `user:session:{user_id}` | `HASH` | 24 hours | Stores active session metadata and last login timestamp. |

---

## 6. Development Seed Data

For initial local development and integration testing:

```sql
-- 1. Insert Default Organization
INSERT INTO organizations (id, name, slug)
VALUES ('a1b2c3d4-e5f6-7890-abcd-ef1234567890', 'WikiMe Core', 'wikime-core')
ON CONFLICT (slug) DO NOTHING;

-- 2. Insert Default Workspace
INSERT INTO workspaces (id, org_id, name, slug)
VALUES ('f47ac10b-58cc-4372-a567-0e02b2c3d479', 'a1b2c3d4-e5f6-7890-abcd-ef1234567890', 'Personal Brain', 'personal-brain')
ON CONFLICT DO NOTHING;

-- 3. Insert Default User (Password: Password123!)
-- Hash generated via Argon2id: $argon2id$v=19$m=65536,t=3,p=4$2q1Hj9Vb...
INSERT INTO users (id, email, password_hash, full_name, is_active)
VALUES (
    '3fa85f64-5717-4562-b3fc-2c963f66afa6',
    'man37@wikime.internal',
    '$argon2id$v=19$m=65536,t=3,p=4$qV9e0m3F8/7p6P4sL1k2wQ$0rM5j3P8X2y8l2K4a7R1v3C9t0N6q4W7e1A8s5D2f9G',
    'Man37',
    TRUE
)
ON CONFLICT (email) DO NOTHING;

-- 4. Associate User with Workspace as OWNER
INSERT INTO workspace_members (workspace_id, user_id, role)
VALUES ('f47ac10b-58cc-4372-a567-0e02b2c3d479', '3fa85f64-5717-4562-b3fc-2c963f66afa6', 'OWNER')
ON CONFLICT DO NOTHING;
```
