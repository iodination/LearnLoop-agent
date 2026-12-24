"""W0 平台能力测试：文件上传/下载/删除，以及内部创建任务。

这些测试只依赖平台自身（create_task 使用核心任务类型 ingest_document）。
"""

import io

import pytest
from werkzeug.datastructures import FileStorage

from core import files as file_store
from core.errors import DomainError


def _storage(data: bytes, name: str = "样本.txt") -> FileStorage:
    return FileStorage(stream=io.BytesIO(data), filename=name)


def test_save_upload_and_read(app):
    meta = file_store.save_upload(_storage(b"hello platform"))
    assert meta["name"] == "样本.txt"
    assert meta["size"] == len(b"hello platform")

    path = file_store.file_path(meta["id"])
    assert path is not None
    assert path.read_text(encoding="utf-8") == "hello platform"


def test_upload_via_http_and_download(app, client):
    resp = client.post(
        "/api/files",
        data={"file": (io.BytesIO(b"abc"), "a.txt")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 201
    meta = resp.get_json()["data"]
    assert meta["size"] == 3

    got = client.get(f"/api/files/{meta['id']}")
    assert got.status_code == 200
    assert got.data == b"abc"
    got.close()   # 释放 send_file 打开的文件句柄（Windows 上否则删除目录会失败）

    deleted = client.delete(f"/api/files/{meta['id']}")
    assert deleted.status_code == 200
    assert client.get(f"/api/files/{meta['id']}").status_code == 404


def test_upload_rejects_empty(app):
    with pytest.raises(DomainError) as exc:
        file_store.save_upload(_storage(b"", "empty.txt"))
    assert exc.value.code == "EMPTY_FILE"


def test_upload_rejects_oversize(app):
    with pytest.raises(DomainError) as exc:
        file_store.save_upload(_storage(b"x" * (1024 * 1024 + 1)), max_mb=1)
    assert exc.value.code == "FILE_TOO_LARGE"


def test_upload_sanitizes_name(app):
    meta = file_store.save_upload(_storage(b"x", "../../evil:name.txt"))
    assert "/" not in meta["name"] and "\\" not in meta["name"]
    assert ":" not in meta["name"]


def test_file_path_rejects_bad_id(app):
    assert file_store.file_path("not-an-id") is None
    assert file_store.delete_upload("not-an-id") is False


def test_create_task_from_host(app):
    from core.host import create_task
    from infra.models import Task, db

    with app.app_context():
        task_id = create_task("ingest_document", {"file_id": "x"})
        assert task_id
        row = db.session.get(Task, task_id)
        assert row is not None
        assert row.type == "ingest_document"
        assert row.state == "QUEUED"


def test_create_task_rejects_unknown_type(app):
    from core.host import create_task

    with app.app_context():
        with pytest.raises(DomainError) as exc:
            create_task("no_such_type")
    assert exc.value.code == "NO_TASK_TYPE"


def test_storage_settings_registered(app):
    from core.registry import settings as settings_reg

    rules = settings_reg.field_rules()
    assert "storage.upload_dir" in rules
    assert "storage.max_upload_mb" in rules
