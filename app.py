"""火花管家 Web 服务入口（FastAPI）。

全部 /api/* 接口需要请求头 X-Auth-Token 校验；
账号上下文通过 X-Account 请求头指定（缺省 default）。
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import os
import threading
import time

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from keeper import __app_name__, __version__, auth, settings
from keeper import accounts as acc_mgr
from keeper import login, logger, runtime, scheduler
from keeper.logger import get_logger
from keeper.store import read_json

log = get_logger("api")

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    scheduler.rebuild()
    log.info("%s v%s 启动完成", __app_name__, __version__)
    yield
    try:
        scheduler._scheduler.shutdown(wait=False)  # noqa: SLF001
    except Exception:
        pass


app = FastAPI(title=__app_name__, version=__version__, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


# ---------- 鉴权依赖 ----------
def require_token(x_auth_token: str | None = Header(default=None), token: str | None = None) -> None:
    if not auth.check_token(x_auth_token or token):
        raise HTTPException(status_code=401, detail="令牌无效")


def require_account(x_account: str | None = Header(default=None)) -> dict:
    return acc_mgr.resolve_account(x_account)


def optional_account(x_account: str | None = Header(default=None)) -> dict | None:
    """可选账号上下文：没带 X-Account 时返回 None（新增账号的扫码登录走临时槽）。"""
    if not x_account:
        return None
    return acc_mgr.get_account(x_account)


def account_view(a: dict) -> dict:
    """账号条目 + 界面需要的统计信息（登录态、火花好友数、定时）。"""
    aid = a["id"]
    cfg = settings.load_account_config(aid)
    friends_data = read_json(settings.account_dir(aid) / settings.FRIENDS_FILE, default={})
    friends = friends_data.get("friends", []) if isinstance(friends_data, dict) else []
    name = a.get("nickname") or a.get("name") or aid
    return {
        "id": aid,
        "name": name,
        "nickname": name,
        "douyin_id": a.get("douyin_id") or "",
        "enabled": bool(a.get("enabled", True)),
        "placeholder": bool(a.get("placeholder")),
        "logged_in": acc_mgr.has_login_state(aid),
        "friends_count": len(friends),
        "schedule_time": cfg.get("schedule_time"),
        "auto_run_enabled": bool(cfg.get("auto_run_enabled", True)),
        "created_at": a.get("created_at"),
    }


# ---------- 请求体模型 ----------
class TokenBody(BaseModel):
    token: str


class CodeBody(BaseModel):
    code: str = ""


class AccountBody(BaseModel):
    name: str


class ToggleBody(BaseModel):
    enabled: bool


class SelectBody(BaseModel):
    names: list[str]
    selected: bool = True


class RunBody(BaseModel):
    mode: str = "send"


class ConfigBody(BaseModel):
    schedule_time: str | None = None
    jitter_minutes: int | None = None
    send_gap_min: int | None = None
    send_gap_max: int | None = None
    messages: list[str] | None = None
    auto_run_enabled: bool | None = None
    allow_first_message: bool | None = None
    first_message_daily_limit: int | None = None
    quick_message: str | None = None
    quick_gap_seconds: float | None = None
    send_mode: str | None = None


class QuickSendBody(BaseModel):
    text: str = ""
    names: list[str] | None = None
    mode: str = "text"  # text=文字；emoji=续火花表情


# ---------- 页面 ----------
@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


# ---------- 鉴权 ----------
@app.post("/api/auth/check")
def auth_check(body: TokenBody):
    return {"ok": auth.check_token(body.token)}


# ---------- 状态 ----------
@app.get("/api/status", dependencies=[Depends(require_token)])
def status(account: dict = Depends(require_account)):
    return {
        "app": __app_name__,
        "version": __version__,
        "running": runtime.current(),
        "accounts": [account_view(a) for a in acc_mgr.visible_accounts()],
        "schedule": scheduler.schedule_snapshot(),
        "login_state": acc_mgr.has_login_state(account["id"]),
        "account_id": account["id"],
    }


# ---------- 账号 ----------
@app.get("/api/accounts", dependencies=[Depends(require_token)])
def list_accounts():
    return {"accounts": [account_view(a) for a in acc_mgr.visible_accounts()]}


@app.post("/api/accounts/{aid}/rename", dependencies=[Depends(require_token)])
def rename_account(aid: str, body: AccountBody):
    a = acc_mgr.rename_account(aid, body.name)
    if not a:
        raise HTTPException(404, "账号不存在")
    return {"ok": True, "account": a}


@app.post("/api/accounts/{aid}/toggle", dependencies=[Depends(require_token)])
def toggle_account(aid: str, body: ToggleBody):
    a = acc_mgr.toggle_account(aid, body.enabled)
    if not a:
        raise HTTPException(404, "账号不存在")
    # 「启用定时」是唯一的定时总开关：同步写进该账号配置的 auto_run_enabled
    try:
        cfg = settings.load_account_config(aid)
        cfg["auto_run_enabled"] = bool(body.enabled)
        settings.save_account_config(aid, cfg)
    except Exception:
        pass
    scheduler.rebuild()
    return {"ok": True, "account": a}


@app.delete("/api/accounts/{aid}", dependencies=[Depends(require_token)])
def delete_account(aid: str):
    if not acc_mgr.delete_account(aid):
        raise HTTPException(404, "账号不存在")
    scheduler.rebuild()
    return {"ok": True}


# ---------- 登录 ----------
@app.post("/api/login/start", dependencies=[Depends(require_token)])
def login_start(account: dict | None = Depends(optional_account)):
    """不带 X-Account＝扫码新增账号；带上＝给该账号重新扫码登录。"""
    return login.start(account["id"] if account else login.NEW_ACCOUNT_SLOT)


@app.get("/api/login/status", dependencies=[Depends(require_token)])
def login_status(account: dict | None = Depends(optional_account)):
    return login.status(account["id"] if account else login.NEW_ACCOUNT_SLOT)


@app.post("/api/login/cancel", dependencies=[Depends(require_token)])
def login_cancel(account: dict | None = Depends(optional_account)):
    return login.cancel(account["id"] if account else login.NEW_ACCOUNT_SLOT)


@app.post("/api/login/code", dependencies=[Depends(require_token)])
def login_code(body: CodeBody, account: dict | None = Depends(optional_account)):
    """二次安全验证时，提交手机收到的短信验证码。"""
    return login.submit_code(account["id"] if account else login.NEW_ACCOUNT_SLOT, body.code)


# ---------- 好友 ----------
@app.get("/api/friends", dependencies=[Depends(require_token)])
def get_friends(account: dict = Depends(require_account)):
    from keeper.store import read_json

    data = read_json(settings.account_dir(account["id"]) / settings.FRIENDS_FILE, default={})
    friends = data.get("friends", []) if isinstance(data, dict) else []
    return {"friends": friends, "synced_at": data.get("synced_at") if isinstance(data, dict) else None}


@app.post("/api/friends/sync", dependencies=[Depends(require_token)])
def sync_friends(account: dict = Depends(require_account)):
    return runtime.run_once(account["id"], mode="sync")


@app.post("/api/friends/select", dependencies=[Depends(require_token)])
def select_friends(body: SelectBody, account: dict = Depends(require_account)):
    from keeper.store import atomic_write_json, read_json

    path = settings.account_dir(account["id"]) / settings.FRIENDS_FILE
    data = read_json(path, default={"friends": []})
    names = set(body.names)
    for f in data.get("friends", []):
        if f.get("name") in names:
            f["selected"] = body.selected
    atomic_write_json(path, data)
    return {"ok": True, "selected": len(names)}


@app.post("/api/friends/auto-select", dependencies=[Depends(require_token)])
def auto_select(account: dict = Depends(require_account)):
    from keeper.store import atomic_write_json, read_json

    path = settings.account_dir(account["id"]) / settings.FRIENDS_FILE
    data = read_json(path, default={"friends": []})
    n = 0
    for f in data.get("friends", []):
        is_spark = f.get("spark_days", 0) > 0 or f.get("spark_state") in ("rekindling", "expiring")
        if is_spark and not f.get("selected"):
            f["selected"] = True
            n += 1
    atomic_write_json(path, data)
    return {"ok": True, "newly_selected": n}


# ---------- 配置 ----------
@app.get("/api/config", dependencies=[Depends(require_token)])
def get_config(account: dict = Depends(require_account)):
    return settings.load_account_config(account["id"])


@app.put("/api/config", dependencies=[Depends(require_token)])
def put_config(body: ConfigBody, account: dict = Depends(require_account)):
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    cfg = {**settings.load_account_config(account["id"]), **patch}
    settings.save_account_config(account["id"], cfg)
    scheduler.rebuild()
    return {"ok": True, "config": cfg}


# ---------- 运行控制 ----------
@app.post("/api/run", dependencies=[Depends(require_token)])
def run_now(body: RunBody, account: dict = Depends(require_account)):
    return runtime.run_once(account["id"], mode=body.mode)


@app.post("/api/stop", dependencies=[Depends(require_token)])
def stop_now():
    runtime.request_stop()
    return {"ok": True}


@app.post("/api/quick-send", dependencies=[Depends(require_token)])
def quick_send(body: QuickSendBody, account: dict = Depends(require_account)):
    return runtime.run_custom(account["id"], body.names, body.text, body.mode)


@app.post("/api/shutdown", dependencies=[Depends(require_token)])
def shutdown_server():
    """控制台左下角「关闭服务」：连同调度器一起停掉整个后端进程。"""
    log.info("收到「关闭服务」请求：正在关闭调度器并退出服务进程…")
    try:
        runtime.request_stop()
    except Exception:
        pass
    try:
        scheduler._scheduler.shutdown(wait=False)  # noqa: SLF001
    except Exception:
        pass

    def _exit() -> None:
        time.sleep(0.4)
        os._exit(0)

    threading.Thread(target=_exit, daemon=True).start()
    return {"ok": True, "message": "服务正在关闭"}


# ---------- 日志 ----------
@app.get("/api/logs", dependencies=[Depends(require_token)])
def get_logs(lines: int = 100):
    return {"lines": logger.recent_lines(min(max(lines, 1), 500))}


if __name__ == "__main__":
    uvicorn.run(app, host=settings.HOST, port=settings.PORT, log_level="info")
