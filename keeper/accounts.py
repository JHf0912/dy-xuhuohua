"""多账号注册表：每个账号独立数据目录，互不串数据。

账号由「扫码登录」产生：登录成功后拿到抖音昵称 + 抖音号，写进注册表。
没登录过任何抖音号时，注册表里只有一条占位记录（placeholder=True），
界面上不展示，所以账号列表会显示 0 条。
"""
from __future__ import annotations

import re
import shutil
import time
from pathlib import Path

from . import settings
from .logger import get_logger
from .store import atomic_write_json, read_json

logger = get_logger("accounts")

_REGISTRY_FILE = settings.DATA_DIR / "accounts.json"


def _placeholder() -> dict:
    return {
        "id": "default",
        "name": "未登录",
        "placeholder": True,
        "enabled": True,
        "created_at": time.time(),
    }


def _load_registry() -> dict:
    data = read_json(_REGISTRY_FILE, default={})
    if not isinstance(data, dict) or not isinstance(data.get("accounts"), list) or not data["accounts"]:
        data = {"accounts": [_placeholder()]}
    else:
        # 兼容旧版注册表：没有抖音号的手动账号视为占位记录，不出现在列表里
        for a in data["accounts"]:
            if "placeholder" not in a and not a.get("douyin_id"):
                a["placeholder"] = True
    return data


def _save_registry(reg: dict) -> None:
    atomic_write_json(_REGISTRY_FILE, reg)


def list_accounts() -> list[dict]:
    """注册表原始条目（含占位记录）。"""
    return _load_registry()["accounts"]


def visible_accounts() -> list[dict]:
    """界面上要展示的账号（真实登录过的抖音号）。"""
    return [a for a in list_accounts() if not a.get("placeholder")]


def get_account(account_id: str) -> dict | None:
    for a in list_accounts():
        if a["id"] == account_id:
            return a
    return None


def resolve_account(account_id: str | None) -> dict:
    """解析账号上下文：未指定或不存在时回退到 default（占位）/第一个账号。"""
    if account_id:
        found = get_account(account_id)
        if found:
            return found
    return get_account("default") or list_accounts()[0]


def upsert_login_account(douyin_id: str, nickname: str = "") -> dict:
    """登录成功后登记账号：按抖音号去重，第一条直接接管占位记录。"""
    douyin_id = (douyin_id or "").strip()
    if not douyin_id:
        raise ValueError("缺少抖音号")
    reg = _load_registry()
    accs = reg["accounts"]
    target = next((a for a in accs if a.get("douyin_id") == douyin_id), None)

    if target is None:
        placeholders = [a for a in accs if a.get("placeholder")]
        real = [a for a in accs if not a.get("placeholder")]
        if not real and placeholders:
            target = placeholders[0]  # 第一条抖音号接管占位记录（沿用原数据目录，平滑迁移）
        else:
            base = re.sub(r"[^\w\u4e00-\u9fff-]", "", douyin_id) or "account"
            acc_id, i = base, 2
            while any(a["id"] == acc_id for a in accs):
                acc_id = f"{base}-{i}"
                i += 1
            target = {"id": acc_id, "enabled": True, "created_at": time.time()}
            accs.append(target)

    was_placeholder = bool(target.get("placeholder"))
    target.update(
        {
            "name": (nickname or "").strip() or douyin_id,
            "nickname": (nickname or "").strip() or douyin_id,
            "douyin_id": douyin_id,
            "placeholder": False,
            "logged_at": time.time(),
        }
    )
    if was_placeholder:  # 占位记录首次登录，默认开启定时
        target["enabled"] = True
    _save_registry(reg)
    settings.account_dir(target["id"])  # 确保目录存在
    logger.info("账号已登记：%s（抖音号 %s → %s）", target["name"], douyin_id, target["id"])
    return target


def adopt_login_state(src_id: str, dst_id: str) -> None:
    """把临时登录槽（_login）里的登录态搬到正式账号目录。"""
    if not src_id or src_id == dst_id:
        return
    src = settings.account_dir(src_id)
    dst = settings.account_dir(dst_id)
    for name in (settings.STATE_FILE, "state_meta.json"):
        s = src / name
        if s.exists():
            shutil.copy2(s, dst / name)
    if src_id.startswith("_"):
        shutil.rmtree(src, ignore_errors=True)
    logger.info("登录态已从 %s 迁移到账号 %s", src_id, dst_id)


def rename_account(account_id: str, name: str) -> dict | None:
    reg = _load_registry()
    for a in reg["accounts"]:
        if a["id"] == account_id:
            a["name"] = name.strip() or a["name"]
            _save_registry(reg)
            return a
    return None


def toggle_account(account_id: str, enabled: bool) -> dict | None:
    reg = _load_registry()
    for a in reg["accounts"]:
        if a["id"] == account_id:
            a["enabled"] = bool(enabled)
            _save_registry(reg)
            return a
    return None


def delete_account(account_id: str) -> bool:
    reg = _load_registry()
    target = next((a for a in reg["accounts"] if a["id"] == account_id), None)
    if target is None:
        return False
    reg["accounts"] = [a for a in reg["accounts"] if a["id"] != account_id]
    if not reg["accounts"]:
        reg["accounts"] = [_placeholder()]
    _save_registry(reg)
    # 数据归档而不是硬删：移到 data/_archived/
    src = settings.account_dir(account_id)
    if src.exists():
        archive = settings.DATA_DIR / "_archived" / f"{account_id}-{int(time.time())}"
        archive.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(archive))
        logger.info("账号 %s 已删除，数据归档至 %s", account_id, archive)
    return True


def has_login_state(account_id: str) -> bool:
    """是否存在可用的登录态文件。"""
    p = settings.account_dir(account_id) / settings.STATE_FILE
    return p.exists() and p.stat().st_size > 200  # 过小的文件视为损坏
