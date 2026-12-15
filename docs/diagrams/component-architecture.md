# Component Architecture

**Last updated:** 2026-08-12

## System Overview

High-level view of the AMS Data Portal components and their relationships.
The frontend communicates with the backend via REST APIs secured by Bearer tokens;
the backend delegates authentication to Keycloak and decides access through its policy manager, which asks
Casbin's enforcer; the enforcer loads and saves the policies through a MongoDB adapter and decides from
each user's policy tree.

```mermaid
graph TB
    subgraph "User Layer"
        User[User Browser]
        Admin[Admin User]
    end

    subgraph "Frontend Layer"
        ReactUI[React Frontend<br/>Port 3000]
    end

    subgraph "Application Layer"
        Backend[Backend API<br/>FastAPI<br/>Port 8000]

        subgraph "Core Components"
            Auth[Authentication<br/>Module]
            Policy[Policy Manager<br/>Casbin's enforcer, deciding from<br/>each user's policy tree]
            Instance[Instance Manager]
            Storage[Storage Agents]
        end
    end

    subgraph "Authentication Layer"
        Keycloak[Keycloak<br/>OIDC Provider<br/>Port 8080]
    end

    subgraph "Storage Backends"
        S3[S3-Compatible<br/>Storage]
        Dummy[Dummy Storage<br/>Testing]
    end

    User -->|HTTPS| ReactUI
    Admin -->|HTTPS| ReactUI
    ReactUI -->|REST API<br/>Bearer Token| Backend
    Backend -->|OIDC/OAuth2| Keycloak
    Backend -->|Enforces Policies| Policy
    Backend -->|Manages Instances| Instance
    Backend -->|Delegates Access| Storage
    Storage -->|Native Presigned URLs| S3
    Storage -->|Mock Operations| Dummy

    style Backend fill:#4A90E2
    style Keycloak fill:#E94B3C
    style ReactUI fill:#61DAFB
    style Policy fill:#FFD700
```

## Backend Core Components

Detailed view of the backend application structure.

```mermaid
graph LR
    subgraph "API Layer v0.1"
        AuthAPI[Auth Endpoints]
        AssetAPI[Asset Access API]
        AdminAPI[Admin Endpoints]
        InstanceAPI[Instance Management API]
    end

    subgraph "Core Business Logic"
        ConnMgr[Connectivity<br/>Manager]
        PolicyMgr[Policy<br/>Manager]
        InstanceMgr[Instance<br/>Manager]
        UserMgr[User<br/>Manager]
    end

    subgraph "Storage Agents"
        S3Agent[S3 Storage<br/>Agent]
        DummyAgent[Dummy Storage<br/>Agent]
        AbstractAgent[Abstract Storage<br/>Agent Interface]
    end

    subgraph "External Services"
        KeycloakSvc[Keycloak<br/>Service]
        S3Backend[S3<br/>Backend]
        MongoSvc[MongoDB<br/>policies]
    end

    AuthAPI --> ConnMgr
    AssetAPI --> ConnMgr
    AdminAPI --> PolicyMgr
    AdminAPI --> UserMgr
    InstanceAPI --> InstanceMgr

    ConnMgr --> AbstractAgent
    InstanceMgr --> AbstractAgent
    AbstractAgent --> S3Agent
    AbstractAgent --> DummyAgent

    AuthAPI -.->|Validates Tokens| KeycloakSvc
    PolicyMgr -.->|Loads and saves policies through Casbin| MongoSvc
    UserMgr -.->|CRUD Operations| KeycloakSvc
    S3Agent -.->|Presigned URLs| S3Backend

    style ConnMgr fill:#4A90E2
    style PolicyMgr fill:#FFD700
    style AbstractAgent fill:#95E1D3
```

## Policy Management Architecture

Casbin's enforcer is extended as `TreeEnforcer`. Casbin's own part is unchanged: it loads the policies
from MongoDB, holds them, and saves each change. The extension replaces only the decision: `enforce` reads
the user's policy tree, and Casbin's matcher is never run. The enforcer builds a user's tree at their first
check, keeps it, and builds it again only when their policies have changed. A check of many paths and the
file tree take the user's tree from the enforcer and walk it in the policy manager. Sequence:
[Access Check Sequences](./sequence-access-check.md).

```mermaid
graph TB
    subgraph "Access Control"
        CheckAccess[Check Access]
        GrantAccess[Grant Access]
        RevokeAccess[Revoke Access]
    end

    subgraph "Policy Manager"
        PolicyMgr[Policy Manager]
        Lister[Lister<br/>one per file tree request]
    end

    subgraph "TreeEnforcer, extending Casbin's Enforcer"
        CasbinStore[Casbin's part<br/>loads, holds and saves the policies]
        Decide[enforce and user_policies<br/>our part]
        PolicyTree[PolicyTree<br/>per user and instance]
    end

    subgraph "External Services"
        PolicyStore[(MongoDB<br/>Policy Store)]
        TreeDB[(PostgreSQL<br/>folders and files)]
    end

    BackendAPI[Backend API] --> CheckAccess
    AdminAPI[Admin API] --> GrantAccess
    AdminAPI --> RevokeAccess

    CheckAccess --> PolicyMgr
    GrantAccess --> PolicyMgr
    RevokeAccess --> PolicyMgr

    PolicyMgr -->|one path: enforce| Decide
    PolicyMgr -.->|many paths or a file tree:<br/>user_policies, then walks the tree| Decide
    Decide -->|builds, keeps and decides from| PolicyTree
    PolicyMgr -.->|makes| Lister
    Lister -.->|one step per child| PolicyTree
    TreeDB -.->|the rows a file tree shows| Lister

    PolicyMgr -->|add, remove| CasbinStore
    CasbinStore --> PolicyStore
    CasbinStore -.->|every change is noted, and the user's policies<br/>are read again at their next check| Decide

    style CasbinStore fill:#FFD700
    style Decide fill:#FFD700
    style PolicyTree fill:#FFD700
    style PolicyMgr fill:#4A90E2
```

## Data Flow

How multiple files are packaged and downloaded through the bundler.

```mermaid
graph LR
    User -->|Select files| Frontend
    Frontend -->|Bundle request + JWT| Backend
    Backend -->|Check access| PolicyManager
    Backend -->|Create source URLs| StorageAgent
    StorageAgent -->|Presigned URLs| Backend
    Backend -->|Start job w/ URLs| Bundler
    Bundler <-->|Read files / store ZIP| S3
    Frontend -.->|Poll status| Backend
    Backend -.->|Check job| Bundler
    Bundler -->|ZIP URL| Backend
    Backend -->|ZIP URL| Frontend
    Frontend -->|Download ZIP| S3

    style Backend fill:#4A90E2
    style PolicyManager fill:#FFD700
    style Bundler fill:#95E1D3
    style S3 fill:#FF9900
```

---

## Component Responsibilities

### Frontend (React)
- User interface and interaction
- Authentication flow (OAuth2/OIDC)
- API communication with Bearer tokens
- File upload/download UI
- Admin dashboard

### Backend (FastAPI)
- REST API endpoints
- JWT token validation
- Policy enforcement via Casbin (MongoDB adapter)
- Storage agent coordination (factory pattern)
- User and instance management
- File-tree metadata service (PostgreSQL)

### Keycloak
- User authentication (OIDC)
- Token issuance (JWT)
- User management
- Role-based access control
- SSO support

### Storage Agents
- Abstract storage interface
- S3 presigned URL generation
- Secret encryption and lifecycle management
- Backend-specific operations

### Casbin Policy Engine
- RBAC policy enforcement
- Fine-grained access control
- Dynamic policy management
- Resource-level permissions
