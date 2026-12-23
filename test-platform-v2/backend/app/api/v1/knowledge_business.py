"""Unified Business Knowledge API (KB vNext: structured cards, Pack sync, XMind import).

Zero ORM imports; thin route layer delegating to `app.services.knowledge.business_kb_service`.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import CurrentUser, require_permission
from app.schemas.common import R
from app.services.knowledge import business_kb_service
from app.services.knowledge.vectorize import embed_pending_chunks_in_new_session

router = APIRouter(prefix="/knowledge", tags=["知识中心-业务知识地图"])


class BusinessCardIn(BaseModel):
    card_type: str = Field(pattern=r"^(domain_glossary|page_spec|user_journey|business_rule)$")
    title: str = Field(min_length=2, max_length=160)
    content: str = Field(min_length=4, max_length=20000)
    module_name: str = Field(default="", max_length=120)
    tags: list[str] | None = None
    metadata: dict[str, Any] | None = None


from app.core.target_env import default_pack_slug


class SyncPackIn(BaseModel):
    pack_slug: str = Field(default_factory=default_pack_slug, min_length=1, max_length=80)


class ImportXmindDirIn(BaseModel):
    directory_path: str = Field(min_length=2, max_length=400)
    include_keywords: list[str] | None = None
    exclude_keywords: list[str] | None = None
    dry_run: bool = False
    max_files: int = Field(default=25, ge=1, le=80)


class DiscoverPageIn(BaseModel):
    url: str = Field(min_length=8, max_length=500)
    client_target: str = Field(default="desktop_chromium", max_length=80)
    module_name: str = Field(default="", max_length=120)
    title: str = Field(default="", max_length=160)


class SyncLanhuIn(BaseModel):
    job_id: int | None = None
    limit: int = Field(default=40, ge=1, le=100)


@router.get("/business-cards", response_model=R[dict], summary="获取业务知识卡片与自然语言测试就绪度")
def list_business_cards(
    card_type: str | None = Query(default=None),
    limit: int = Query(default=80, ge=1, le=200),
    current: CurrentUser = Depends(require_permission("knowledge:view")),
    db: Session = Depends(get_db),
):
    data = business_kb_service.list_business_cards(
        db, current.project_id or 0, card_type=card_type, limit=limit
    )
    return R.ok(data)


@router.post("/business-cards", response_model=R[dict], status_code=201, summary="新增或更新结构化业务知识卡片")
def upsert_business_card(
    body: BusinessCardIn,
    current: CurrentUser = Depends(require_permission("knowledge:manage")),
    db: Session = Depends(get_db),
):
    try:
        res = business_kb_service.upsert_business_card(
            db,
            current.project_id or 0,
            card_type=body.card_type,
            title=body.title,
            content=body.content,
            module_name=body.module_name,
            tags=body.tags,
            metadata=body.metadata,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    if res.get("source_id") and not res.get("deduplicated"):
        embed_pending_chunks_in_new_session(current.project_id or 0, source_id=res["source_id"])
    return R.ok(res)


@router.post("/sync-pack", response_model=R[dict], summary="将 Project Pack 知识/规则/接口目录同步至统一知识库")
def sync_pack_knowledge(
    body: SyncPackIn,
    current: CurrentUser = Depends(require_permission("knowledge:manage")),
    db: Session = Depends(get_db),
):
    try:
        res = business_kb_service.sync_pack_to_knowledge_base(
            db, current.project_id or 0, body.pack_slug
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=f"未找到 Project Pack: {body.pack_slug}") from exc
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    if res.get("synced_sources", 0) > 0:
        embed_pending_chunks_in_new_session(current.project_id or 0)
    return R.ok(res)


@router.post("/import-xmind", response_model=R[dict], summary="上传并筛选单个 XMind 文件到业务知识库")
def upload_xmind(
    file: UploadFile,
    current: CurrentUser = Depends(require_permission("knowledge:manage")),
    db: Session = Depends(get_db),
):
    if file.size is None or file.size > 10 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="XMind 文件大小不能超过 10 MB")
    project_id = current.project_id or 0
    try:
        res = business_kb_service.import_xmind_upload(db, project_id, file.filename or "", file.file)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    if res["source_id"] is not None:
        embed_pending_chunks_in_new_session(project_id, source_id=res["source_id"])
    return R.ok(res)


@router.post("/import-xmind-dir", response_model=R[dict], summary="筛选并导入本地 XMind 测试用例目录到知识库")
def import_xmind_directory(
    body: ImportXmindDirIn,
    current: CurrentUser = Depends(require_permission("knowledge:manage")),
    db: Session = Depends(get_db),
):
    try:
        res = business_kb_service.import_xmind_directory(
            db,
            current.project_id or 0,
            body.directory_path,
            include_keywords=body.include_keywords,
            exclude_keywords=body.exclude_keywords,
            dry_run=body.dry_run,
            max_files=body.max_files,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not body.dry_run:
        db.commit()
        if res.get("imported_sources", 0) > 0:
            embed_pending_chunks_in_new_session(current.project_id or 0)
    return R.ok(res)


@router.post("/discover-page", response_model=R[dict], status_code=201, summary="自动探测实时页面结构并沉淀为页面规范知识")
def discover_page_knowledge(
    body: DiscoverPageIn,
    current: CurrentUser = Depends(require_permission("knowledge:manage")),
    db: Session = Depends(get_db),
):
    try:
        res = business_kb_service.discover_page_to_knowledge(
            db,
            current.project_id or 0,
            url=body.url,
            client_target=body.client_target,
            module_name=body.module_name,
            title=body.title,
        )
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    if res.get("source_id") and not res.get("deduplicated"):
        embed_pending_chunks_in_new_session(current.project_id or 0, source_id=res["source_id"])
    return R.ok(res)


@router.post("/sync-lanhu", response_model=R[dict], summary="将蓝湖证据页面（DOM+OCR）同步至统一页面规范知识库")
def sync_lanhu_knowledge(
    body: SyncLanhuIn | None = None,
    current: CurrentUser = Depends(require_permission("knowledge:manage")),
    db: Session = Depends(get_db),
):
    res = business_kb_service.sync_lanhu_pages_to_kb(
        db,
        current.project_id or 0,
        job_id=body.job_id if body else None,
        limit=body.limit if body else 40,
    )
    db.commit()
    if res.get("synced_sources", 0) > 0:
        embed_pending_chunks_in_new_session(current.project_id or 0)
    return R.ok(res)
