"""
Per-project RBAC tables, living INSIDE each project's own Postgres schema
(the same schema that holds the project's domain models, projects.pg_schema):

    project "riyadha"  (schema riyadha)
        riyadha.rbac_role              id (uuid text) PK, name, description, created_at
        riyadha.rbac_role_permission   role_id -> rbac_role, permission_id -> public.rbac_permissions
        riyadha.rbac_user_role         user_id -> idam."user", role_id -> rbac_role

(prefixed "rbac_" so they can never clash with a domain model table of the same name.)

The permission CATALOGUE (public.rbac_resources / rbac_permissions) stays shared, so
a "permission" means the same thing everywhere - only WHICH roles exist and WHAT
each role may do is separate per project.

Because the tables sit in the project's schema:
  * renaming a project (ALTER SCHEMA ... RENAME) carries the tables along - nothing to do
  * deleting a project drops them (drop_tables)

migrate_from_idam() moves tables created by the earlier version (idam.<project>_role ...)
into the project schemas, keeping their rows.

Prerequisites (run once): python -m app.db.init_rbac ; python -m app.idam.init_idam
"""
import uuid

from ....core.database import ensure_pool, execute, fetch, fetchrow

ROLE, ROLE_PERM, USER_ROLE = "rbac_role", "rbac_role_permission", "rbac_user_role"
_OLD_REGISTRY = "idam.project_rbac_table"      # earlier version (tables in idam)
_ready: set[str] = set()                        # schemas whose 3 tables are known to exist


def _t(schema: str, table: str) -> str:
    # schema comes from projects.pg_schema (built from [a-z0-9_] slugs); refuse anything odd
    if '"' in schema:
        raise ValueError(f"Unsafe schema name: {schema!r}")
    return f'"{schema}"."{table}"'


async def _exists(schema: str, table: str) -> bool:
    row = await fetchrow("SELECT to_regclass($1) AS t", _t(schema, table))
    return row["t"] is not None


async def schema_of(project_id) -> str | None:
    """Schema that holds this project's role tables, or None if they don't exist yet.
    Creates nothing."""
    from . import datastore_repo
    schema = await datastore_repo.project_schema_name(project_id)
    if not schema or schema == "public":
        return None
    if schema in _ready:
        return schema
    if await _exists(schema, ROLE) and await _exists(schema, USER_ROLE):
        _ready.add(schema)
        return schema
    return None


async def ensure_tables(project_id) -> str:
    """Create the project's role tables inside its schema if needed (idempotent).
    Returns the schema name."""
    from . import datastore_repo
    pid = int(project_id)
    proj = await fetchrow("SELECT id FROM projects WHERE id = $1", pid)
    if not proj:
        raise ValueError(f"Project {pid} does not exist")
    schema = await datastore_repo.ensure_project_schema(pid)     # creates the schema if needed
    if schema == "public":
        raise ValueError(f"Project {pid} has no schema")
    if schema in _ready:
        return schema

    await execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_t(schema, ROLE)} (
            id          VARCHAR PRIMARY KEY,
            name        VARCHAR NOT NULL UNIQUE,
            description VARCHAR,
            created_at  TIMESTAMP NOT NULL DEFAULT NOW()
        )
        """
    )
    await execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_t(schema, ROLE_PERM)} (
            role_id       VARCHAR NOT NULL REFERENCES {_t(schema, ROLE)}(id) ON DELETE CASCADE,
            permission_id VARCHAR NOT NULL REFERENCES public.rbac_permissions(id) ON DELETE CASCADE,
            PRIMARY KEY (role_id, permission_id)
        )
        """
    )
    await execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_t(schema, USER_ROLE)} (
            user_id    BIGINT  NOT NULL REFERENCES idam."user"(id) ON DELETE CASCADE,
            role_id    VARCHAR NOT NULL REFERENCES {_t(schema, ROLE)}(id) ON DELETE CASCADE,
            created_at TIMESTAMP NOT NULL DEFAULT NOW(),
            PRIMARY KEY (user_id, role_id)
        )
        """
    )
    _ready.add(schema)
    return schema


async def rename_tables(project_id, new_project_name: str) -> str | None:
    """Kept for callers: the tables live in the project schema, so a schema rename
    already carries them. Just forget the cached name."""
    _ready.clear()
    return await schema_of(project_id)


async def drop_tables(project_id) -> None:
    schema = await schema_of(project_id)
    if schema:
        for table in (USER_ROLE, ROLE_PERM, ROLE):          # children first
            await execute(f"DROP TABLE IF EXISTS {_t(schema, table)}")
        _ready.discard(schema)


async def migrate_from_idam() -> list[str]:
    """Move idam.<project>_role / _role_permission / _user_role (earlier version) into
    each project's schema as rbac_role / rbac_role_permission / rbac_user_role, keeping
    rows. Safe to re-run. Returns log lines."""
    from . import datastore_repo
    log: list[str] = []
    if not (await fetchrow("SELECT to_regclass($1) AS t", _OLD_REGISTRY))["t"]:
        return log
    for r in await fetch(f"SELECT project_id, prefix FROM {_OLD_REGISTRY} ORDER BY project_id"):
        pid, prefix = r["project_id"], r["prefix"]
        schema = await datastore_repo.ensure_project_schema(pid)
        if schema == "public":
            continue
        for old_name, new_name in ((prefix + "_role", ROLE), (prefix + "_role_permission", ROLE_PERM),
                                   (prefix + "_user_role", USER_ROLE)):
            old_exists = (await fetchrow("SELECT to_regclass($1) AS t", f'idam."{old_name}"'))["t"]
            if not old_exists or await _exists(schema, new_name):
                continue
            await execute(f'ALTER TABLE idam."{old_name}" SET SCHEMA "{schema}"')
            await execute(f'ALTER TABLE "{schema}"."{old_name}" RENAME TO "{new_name}"')
            log.append(f"idam.{old_name} -> {schema}.{new_name}")
        await execute(f"DELETE FROM {_OLD_REGISTRY} WHERE project_id = $1", pid)
    if not await fetchrow(f"SELECT 1 FROM {_OLD_REGISTRY} LIMIT 1"):
        await execute(f"DROP TABLE IF EXISTS {_OLD_REGISTRY}")
    return log


# ── Roles ─────────────────────────────────────────────────────────────────────

def _ts(v):
    return v.isoformat() if hasattr(v, "isoformat") else (str(v) if v is not None else None)


def _role(r) -> dict:
    return {"id": r["id"], "name": r["name"], "description": r["description"],
            "created_at": _ts(r["created_at"])}


async def list_roles(project_id) -> list[dict]:
    p = await ensure_tables(project_id)
    rows = await fetch(f"SELECT * FROM {_t(p, ROLE)} ORDER BY LOWER(name)")
    return [_role(r) for r in rows]


async def get_role(project_id, role_id) -> dict | None:
    p = await ensure_tables(project_id)
    r = await fetchrow(f"SELECT * FROM {_t(p, ROLE)} WHERE id = $1", role_id)
    return _role(r) if r else None


async def get_role_by_name(project_id, name) -> dict | None:
    p = await ensure_tables(project_id)
    r = await fetchrow(f"SELECT * FROM {_t(p, ROLE)} WHERE LOWER(name) = LOWER($1)", name)
    return _role(r) if r else None


async def create_role(project_id, name, description=None) -> dict:
    p = await ensure_tables(project_id)
    r = await fetchrow(
        f"INSERT INTO {_t(p, ROLE)} (id, name, description) VALUES ($1,$2,$3) RETURNING *",
        str(uuid.uuid4()), name, description,
    )
    return _role(r)


async def delete_role(project_id, role_id) -> None:
    p = await ensure_tables(project_id)
    # role_permission / user_role rows go with it (ON DELETE CASCADE)
    await execute(f"DELETE FROM {_t(p, ROLE)} WHERE id = $1", role_id)


# ── Role <-> permission ───────────────────────────────────────────────────────

async def get_role_permissions(project_id, role_id) -> list[dict]:
    p = await ensure_tables(project_id)
    rows = await fetch(
        f"""
        SELECT pm.id, pm.resource_id, pm.action, rs.name AS resource
        FROM {_t(p, ROLE_PERM)} rp
        JOIN rbac_permissions pm ON pm.id = rp.permission_id
        JOIN rbac_resources   rs ON rs.id = pm.resource_id
        WHERE rp.role_id = $1
        ORDER BY LOWER(rs.name), pm.action
        """,
        role_id,
    )
    return [dict(r) for r in rows]


async def set_role_permissions(project_id, role_id, permission_ids: list[str]) -> None:
    """Replace the role's permission set atomically."""
    p = await ensure_tables(project_id)
    pool = await ensure_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(f"DELETE FROM {_t(p, ROLE_PERM)} WHERE role_id = $1", role_id)
            if permission_ids:
                await conn.executemany(
                    f"INSERT INTO {_t(p, ROLE_PERM)} (role_id, permission_id) "
                    f"VALUES ($1,$2) ON CONFLICT DO NOTHING",
                    [(role_id, x) for x in permission_ids],
                )


# ── User <-> role (inside one project) ────────────────────────────────────────

async def replace_user_roles(conn, project_id, user_id, role_ids: list[str]) -> None:
    """Use inside the caller's transaction. Tables must already exist (ensure_tables)."""
    p = await schema_of(project_id)
    if p is None:
        raise ValueError(f"Project {project_id} has no role tables yet")
    uid = int(user_id)
    await conn.execute(f"DELETE FROM {_t(p, USER_ROLE)} WHERE user_id = $1", uid)
    if role_ids:
        await conn.executemany(
            f"INSERT INTO {_t(p, USER_ROLE)} (user_id, role_id) VALUES ($1,$2) "
            f"ON CONFLICT DO NOTHING",
            [(uid, rid) for rid in role_ids],
        )


async def clear_user_roles(conn, project_id, user_id) -> None:
    p = await schema_of(project_id)
    if p:
        await conn.execute(f"DELETE FROM {_t(p, USER_ROLE)} WHERE user_id = $1", int(user_id))


async def roles_by_user(project_id) -> dict[str, list[dict]]:
    """{user_id: [{id, name}]} for everyone holding a role in this project."""
    p = await schema_of(project_id)
    if not p:
        return {}
    rows = await fetch(
        f"SELECT ur.user_id, r.id, r.name FROM {_t(p, USER_ROLE)} ur "
        f"JOIN {_t(p, ROLE)} r ON r.id = ur.role_id ORDER BY r.name"
    )
    out: dict[str, list] = {}
    for r in rows:
        out.setdefault(str(r["user_id"]), []).append({"id": r["id"], "name": r["name"]})
    return out


async def _prefixes(project_id, all_projects: bool) -> list[str]:
    """Schemas to read role tables from (named _prefixes for the callers below)."""
    if all_projects:
        out = []
        for r in await fetch("SELECT pg_schema FROM projects WHERE pg_schema IS NOT NULL"):
            sch = r["pg_schema"]
            if sch in _ready or (sch != "public" and await _exists(sch, ROLE)
                                 and await _exists(sch, USER_ROLE)):
                _ready.add(sch)
                out.append(sch)
        return out
    if project_id is None:
        return []
    p = await schema_of(project_id)
    return [p] if p else []


async def user_roles(user_id, project_id=None, all_projects=False) -> list[dict]:
    """Project roles of a user in one project (or in every project)."""
    out: list[dict] = []
    for p in await _prefixes(project_id, all_projects):
        rows = await fetch(
            f"SELECT r.id, r.name, r.description FROM {_t(p, USER_ROLE)} ur "
            f"JOIN {_t(p, ROLE)} r ON r.id = ur.role_id WHERE ur.user_id = $1",
            int(user_id),
        )
        out.extend(dict(r) for r in rows)
    return out


async def user_permissions(user_id, project_id=None, all_projects=False) -> list[dict]:
    """Effective [{resource, action}] from the user's project roles."""
    out: list[dict] = []
    for p in await _prefixes(project_id, all_projects):
        rows = await fetch(
            f"""
            SELECT DISTINCT rs.name AS resource, pm.action
            FROM {_t(p, USER_ROLE)} ur
            JOIN {_t(p, ROLE_PERM)} rp ON rp.role_id = ur.role_id
            JOIN rbac_permissions pm ON pm.id = rp.permission_id
            JOIN rbac_resources   rs ON rs.id = pm.resource_id
            WHERE ur.user_id = $1
            """,
            int(user_id),
        )
        out.extend({"resource": r["resource"], "action": r["action"]} for r in rows)
    return out