"""Supabase Storage integration for Relate graph archives."""
import os
import zipfile
from pathlib import Path

import httpx
from fastapi import HTTPException

from database import sql

SB_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SB_SERVICE = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
SB_BUCKET = os.environ.get("SUPABASE_STORAGE_BUCKET", "repo-graphs")
SB_STORAGE = bool(SB_URL and SB_SERVICE)

def storage_key(repository_id: str) -> str:
    row = sql("SELECT user_id FROM repos WHERE id=?", repository_id, one=True)
    owner_id = (row or {}).get("user_id") or "public-demo"
    return f"{owner_id}/{repository_id}/graph.zip"

def pack_graph(repository_id: str, graphs_dir: Path) -> Path:
    files = list(graphs_dir.glob(f"{repository_id}.rl*"))
    if not files:
        raise RuntimeError("Relate graph store was not created.")
    archive = graphs_dir / f".{repository_id}.upload.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        for item in files:
            if item.is_file():
                z.write(item, item.name)
            elif item.is_dir():
                for child in item.rglob("*"):
                    if child.is_file():
                        z.write(child, str(child.relative_to(graphs_dir)))
    return archive

def persist_graph(repository_id: str, graphs_dir: Path) -> None:
    if not SB_STORAGE:
        raise RuntimeError("Graph persistence is not configured. Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY.")
    archive = pack_graph(repository_id, graphs_dir)
    key = storage_key(repository_id)
    try:
        headers = {
            "apikey": SB_SERVICE,
            "Authorization": f"Bearer {SB_SERVICE}",
            "Content-Type": "application/zip",
            "x-upsert": "true",
        }
        response = httpx.post(
            f"{SB_URL}/storage/v1/object/{SB_BUCKET}/{key}",
            headers=headers,
            content=archive.read_bytes(),
            timeout=120,
        )
        if response.is_error:
            raise RuntimeError(f"Supabase Storage upload failed ({response.status_code}): {response.text[:250]}")
        sql(
            "INSERT INTO graph_snapshots(repository_id,storage_path,created_at,status) VALUES(?,?,?,'ready')",
            repository_id, key, __import__("time").time()
        )
    finally:
        archive.unlink(missing_ok=True)

def restore_graph(repository_id: str, graphs_dir: Path) -> bool:
    if any(graphs_dir.glob(f"{repository_id}.rl*")):
        return True
    if not SB_STORAGE:
        return False
    key = storage_key(repository_id)
    headers = {"apikey": SB_SERVICE, "Authorization": f"Bearer {SB_SERVICE}"}
    response = httpx.get(f"{SB_URL}/storage/v1/object/{SB_BUCKET}/{key}", headers=headers, timeout=120)
    if response.status_code == 404:
        return False
    if response.is_error:
        raise HTTPException(502, f"Supabase Storage download failed ({response.status_code}).")
    archive = graphs_dir / f".{repository_id}.download.zip"
    archive.write_bytes(response.content)
    try:
        with zipfile.ZipFile(archive) as z:
            for name in z.namelist():
                target = Path(name)
                if target.is_absolute() or ".." in target.parts:
                    raise RuntimeError("Unsafe graph archive path.")
                if not (name.startswith(repository_id + ".rl") or name.startswith(repository_id + ".rl/")):
                    raise RuntimeError("Unexpected file in graph archive.")
            z.extractall(graphs_dir)
    finally:
        archive.unlink(missing_ok=True)
    return True

def delete_graph(repository_id: str) -> None:
    if not SB_STORAGE:
        return
    key = storage_key(repository_id)
    headers = {"apikey": SB_SERVICE, "Authorization": f"Bearer {SB_SERVICE}"}
    response = httpx.delete(f"{SB_URL}/storage/v1/object/{SB_BUCKET}/{key}", headers=headers, timeout=20)
    if response.is_error and response.status_code != 404:
        raise HTTPException(502, "Could not delete graph archive from Supabase Storage.")
