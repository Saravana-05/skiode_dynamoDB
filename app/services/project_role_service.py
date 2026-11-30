"""
Project roles: each project has its own roles and role -> permission grants
(tables <project>_role / <project>_role_permission, see project_role_repo).

Permissions are picked from the shared catalogue (rbac_permissions); only the
roles and what each role may do are separate per project.
"""
from fastapi import HTTPException

from ..db.repositories import rbac_repo
from ..db.repositories.postgres import project_repo, project_role_repo


def _bad(msg: str, code: int = 400):
    raise HTTPException(status_code=code, detail=msg)


async def _project_or_404(project_id: str) -> dict:
    project = await project_repo.get_project(project_id)
    if not project:
        _bad(f"Project '{project_id}' not found", 404)
    return project


async def _role_or_404(project_id: str, role_id: str) -> dict:
    role = await project_role_repo.get_role(project_id, role_id)
    if not role:
        _bad("Role not found in this project", 404)
    return role


async def list_roles(project_id: str) -> dict:
    await _project_or_404(project_id)
    roles = await project_role_repo.list_roles(project_id)
    schema = await project_role_repo.schema_of(project_id)
    return {"status": "success", "count": len(roles),
            "table": f"{schema}.{project_role_repo.ROLE}" if schema else None,
            "data": roles}


async def create_role(project_id: str, name: str, description: str | None) -> dict:
    await _project_or_404(project_id)
    name = (name or "").strip()
    if not name:
        _bad("Role name is required")
    if len(name) > 100:
        _bad("Role name is too long (max 100 characters)")
    if await project_role_repo.get_role_by_name(project_id, name):
        _bad(f"Role '{name}' already exists in this project", 409)
    role = await project_role_repo.create_role(project_id, name, (description or "").strip() or None)
    return {"status": "success", "data": role}


async def get_role(project_id: str, role_id: str) -> dict:
    await _project_or_404(project_id)
    role = await _role_or_404(project_id, role_id)
    role["permissions"] = await project_role_repo.get_role_permissions(project_id, role_id)
    return {"status": "success", "data": role}


async def delete_role(project_id: str, role_id: str) -> dict:
    await _project_or_404(project_id)
    await _role_or_404(project_id, role_id)
    await project_role_repo.delete_role(project_id, role_id)
    return {"status": "success", "message": "Role deleted"}


async def set_role_permissions(project_id: str, role_id: str, permission_ids: list[str]) -> dict:
    await _project_or_404(project_id)
    await _role_or_404(project_id, role_id)
    ids = list(dict.fromkeys(permission_ids))
    for pid in ids:
        if not await rbac_repo.get_permission(pid):
            _bad(f"Permission not found: {pid}", 400)
    await project_role_repo.set_role_permissions(project_id, role_id, ids)
    return {"status": "success", "data": await project_role_repo.get_role_permissions(project_id, role_id)}