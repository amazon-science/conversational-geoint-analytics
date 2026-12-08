-- migrate:up
SET ROLE warden_user;
SET search_path TO warden;

-- Workspaces table
-- workspace_type determines both behavior and access:
--   personal: Auto-created, single owner, no members, private
--   team: Invite-only, multiple members with roles
--   public: Anyone authenticated can view (read-only for non-members)
CREATE TABLE IF NOT EXISTS workspaces (
    id VARCHAR(255) PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    workspace_type VARCHAR(20) NOT NULL DEFAULT 'team'
        CHECK (workspace_type IN ('personal', 'team', 'public')),
    owner_id VARCHAR(255),
    settings JSONB DEFAULT '{}',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    archived_at TIMESTAMP WITH TIME ZONE
);

CREATE INDEX IF NOT EXISTS idx_workspaces_owner ON workspaces(owner_id);
CREATE INDEX IF NOT EXISTS idx_workspaces_type ON workspaces(workspace_type);

-- User-workspace memberships
CREATE TABLE IF NOT EXISTS user_workspace_memberships (
    user_id VARCHAR(255) NOT NULL,
    workspace_id VARCHAR(255) NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    role VARCHAR(50) DEFAULT 'member'
        CHECK (role IN ('owner', 'member', 'viewer')),
    invited_by VARCHAR(255),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    last_accessed_at TIMESTAMP WITH TIME ZONE,
    PRIMARY KEY (user_id, workspace_id)
);

CREATE INDEX IF NOT EXISTS idx_user_workspace_memberships_user ON user_workspace_memberships(user_id);
CREATE INDEX IF NOT EXISTS idx_user_workspace_memberships_workspace ON user_workspace_memberships(workspace_id);

-- Delegation grants table
CREATE TABLE IF NOT EXISTS delegation_grants (
    id VARCHAR(255) PRIMARY KEY,
    delegator_id VARCHAR(255) NOT NULL,
    delegate_id VARCHAR(255) NOT NULL,
    delegate_type VARCHAR(50) NOT NULL CHECK (delegate_type IN ('agent', 'service')),
    workspace_id VARCHAR(255) NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    scopes TEXT[] DEFAULT '{}',
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    revoked_at TIMESTAMP WITH TIME ZONE,
    max_executions INTEGER,
    execution_count INTEGER DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_delegation_grants_delegator ON delegation_grants(delegator_id);
CREATE INDEX IF NOT EXISTS idx_delegation_grants_delegate ON delegation_grants(delegate_id);
CREATE INDEX IF NOT EXISTS idx_delegation_grants_workspace ON delegation_grants(workspace_id);
CREATE INDEX IF NOT EXISTS idx_delegation_grants_active ON delegation_grants(expires_at) WHERE revoked_at IS NULL;

-- Resource-level permissions table
-- Enables fine-grained access control: "can user X do action Y on resource Z in workspace W?"
-- workspace_id NULL = platform-level grant (applies across all workspaces)
-- subject_type='role' + subject_id='member' = grant to all users with that role
-- resource_id='*' = wildcard (all resources of that type)
CREATE TABLE IF NOT EXISTS resource_permissions (
    id              VARCHAR(255) PRIMARY KEY,
    workspace_id    VARCHAR(255) REFERENCES workspaces(id) ON DELETE CASCADE,
    subject_id      VARCHAR(255) NOT NULL,
    subject_type    VARCHAR(50) NOT NULL DEFAULT 'user'
                    CHECK (subject_type IN ('user', 'role', 'service', 'agent')),
    action          VARCHAR(50) NOT NULL
                    CHECK (action IN ('read', 'write', 'execute', 'manage', '*')),
    resource_type   VARCHAR(100) NOT NULL,
    resource_id     VARCHAR(255) NOT NULL,
    granted_by      VARCHAR(255) NOT NULL,
    expires_at      TIMESTAMP WITH TIME ZONE,
    created_at      TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    revoked_at      TIMESTAMP WITH TIME ZONE,
    revoked_by      VARCHAR(255),
    conditions      JSONB DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_resource_permissions_workspace
    ON resource_permissions(workspace_id);
CREATE INDEX IF NOT EXISTS idx_resource_permissions_subject
    ON resource_permissions(subject_id, subject_type);
CREATE INDEX IF NOT EXISTS idx_resource_permissions_resource
    ON resource_permissions(resource_type, resource_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_resource_permissions_unique_active
    ON resource_permissions(workspace_id, subject_id, subject_type, action, resource_type, resource_id)
    WHERE revoked_at IS NULL;

-- Authorization audit log — immutable record of every authorization decision
CREATE TABLE IF NOT EXISTS authorization_audit_log (
    id              VARCHAR(255) PRIMARY KEY,
    event_time      TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    principal_id    VARCHAR(255) NOT NULL,
    principal_type  VARCHAR(50),
    workspace_id    VARCHAR(255),
    action          VARCHAR(50),
    resource        VARCHAR(512),
    decision        VARCHAR(10) NOT NULL CHECK (decision IN ('allowed', 'denied')),
    reason          TEXT,
    grant_id        VARCHAR(255),
    delegate_id     VARCHAR(255),
    execution_id    VARCHAR(255),
    request_id      VARCHAR(255),
    metadata        JSONB DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_audit_log_principal
    ON authorization_audit_log(principal_id);
CREATE INDEX IF NOT EXISTS idx_audit_log_workspace
    ON authorization_audit_log(workspace_id);
CREATE INDEX IF NOT EXISTS idx_audit_log_event_time
    ON authorization_audit_log(event_time);
CREATE INDEX IF NOT EXISTS idx_audit_log_decision
    ON authorization_audit_log(decision);
CREATE INDEX IF NOT EXISTS idx_audit_log_request_id
    ON authorization_audit_log(request_id);

-- Sessions table: Warden-owned session store (better-auth compatible).
-- Better-auth's custom adapter routes all session CRUD through Warden's API.
CREATE TABLE IF NOT EXISTS sessions (
    id VARCHAR(255) PRIMARY KEY,
    token VARCHAR(255) NOT NULL UNIQUE,
    user_id VARCHAR(255) NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    ip_address VARCHAR(45),
    user_agent VARCHAR(500),
    impersonated_by VARCHAR(255),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_sessions_token ON sessions(token);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at);

-- Users table: Warden-owned identity store (better-auth compatible).
-- Better-auth's custom adapter routes all user CRUD through Warden's API.
CREATE TABLE IF NOT EXISTS users (
    id VARCHAR(255) PRIMARY KEY,
    email VARCHAR(255) UNIQUE NOT NULL,
    name VARCHAR(255),
    image VARCHAR(500),
    email_verified BOOLEAN DEFAULT FALSE,
    role VARCHAR(50) DEFAULT 'user',
    banned BOOLEAN DEFAULT FALSE,
    ban_reason VARCHAR(500),
    ban_expires TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);

-- Accounts table: OAuth provider accounts (better-auth compatible).
-- Token fields store encrypted values (KMS encryption handled by Warden).
CREATE TABLE IF NOT EXISTS accounts (
    id VARCHAR(255) PRIMARY KEY,
    account_id VARCHAR(255) NOT NULL,
    provider_id VARCHAR(50) NOT NULL,
    user_id VARCHAR(255) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    access_token VARCHAR(4000),
    refresh_token VARCHAR(4000),
    id_token VARCHAR(8000),
    expires_at TIMESTAMP WITH TIME ZONE,
    access_token_expires_at TIMESTAMP WITH TIME ZONE,
    refresh_token_expires_at TIMESTAMP WITH TIME ZONE,
    scope VARCHAR(1000),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_accounts_provider ON accounts(provider_id, account_id);
CREATE INDEX IF NOT EXISTS idx_accounts_user ON accounts(user_id);

-- Verifications table: email/phone verification codes (better-auth compatible).
CREATE TABLE IF NOT EXISTS verifications (
    id VARCHAR(255) PRIMARY KEY,
    identifier VARCHAR(255) NOT NULL,
    value VARCHAR(255) NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_verifications_identifier ON verifications(identifier);

RESET ROLE;

-- migrate:down
SET ROLE warden_user;
SET search_path TO warden;

DROP TABLE IF EXISTS verifications;
DROP TABLE IF EXISTS accounts;
DROP TABLE IF EXISTS sessions;
DROP TABLE IF EXISTS authorization_audit_log;
DROP TABLE IF EXISTS resource_permissions;
DROP TABLE IF EXISTS delegation_grants;
DROP TABLE IF EXISTS user_workspace_memberships;
DROP TABLE IF EXISTS workspaces;
DROP TABLE IF EXISTS users;

RESET ROLE;
