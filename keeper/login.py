"""扫码登录会话管理（独立实现）。

流程：queuing → starting → waiting_scan → success / expired / failed / cancelled
- 直接打开抖音聊天页（isPopup=1），登录面板直出
- 预点击序列：收面板 → 切「扫码登录」→ 点二维码容器
- 二维码提取：多选择器 + iframe 兜底 + http 转 base64 + 整页截图保底
- 过期检测 + 自动刷新（限 5 次）；登录成功判定多 Cookie 变体
- 二次刷脸验证：按尺寸启发式扫 img/canvas 取新码
- 硬超时看门狗防线程卡死
"""
from __future__ import annotations

import base64
import random
import subprocess
import threading
import time

import requests
from playwright.sync_api import sync_playwright

from . import accounts, settings
from .browser import _slots
from .logger import get_logger
from .store import atomic_write_json

logger = get_logger("login")

CHAT_URL = "https://www.douyin.com/chat?isPopup=1"
PROFILE_URL = "https://www.douyin.com/user/self"
NEW_ACCOUNT_SLOT = "_login"  # 新增账号时的临时登录槽，登录成功后再迁移到正式账号目录
SESSION_TIMEOUT = 300
QR_REFRESH_LIMIT = 5
_ACTIVE_STATES = ("queuing", "starting", "waiting_scan", "need_code", "waiting_verify")

_LOGIN_COOKIE_NAMES = {"sessionid", "sessionid_ss", "sid_tt", "sid_guard", "uid_tt"}
_QR_SELECTORS = [
    "#animate_qrcode_container img",
    '[data-e2e="login-qrcode"] img',
    'div[class*="qrcode"] img',
]
_QR_EXPIRED_TEXTS = ["二维码已过期", "已失效", "已过期", "点击刷新", "刷新"]

_WEBGL_SPOOF = (
    "const _spoof=(proto)=>{const g=proto.getParameter;"
    "proto.getParameter=function(p){if(p===37445)return 'Intel Inc.';"
    "if(p===37446)return 'Intel Iris OpenGL Engine';return g.apply(this,[p]);};};"
    "if(window.WebGLRenderingContext)_spoof(WebGLRenderingContext.prototype);"
    "if(window.WebGL2RenderingContext)_spoof(WebGL2RenderingContext.prototype);"
)

_FACE_QR_JS = """
() => {
    const pick = (el) => {
        const rect = el.getBoundingClientRect();
        if (rect.width < 100 || rect.width > 350 || Math.abs(rect.width - rect.height) > 15) return null;
        const src = el.src || "";
        if (src.includes("base64,")) return src;
        try {
            const c = document.createElement("canvas");
            c.width = el.naturalWidth || rect.width;
            c.height = el.naturalHeight || rect.height;
            c.getContext("2d").drawImage(el, 0, 0, c.width, c.height);
            return c.toDataURL("image/png");
        } catch (e) { return null; }
    };
    const imgs = document.querySelectorAll("img");
    for (let i = imgs.length - 1; i >= 0; i--) {
        const r = pick(imgs[i]);
        if (r) return r;
    }
    const canvases = document.querySelectorAll("canvas");
    for (let j = canvases.length - 1; j >= 0; j--) {
        const c = canvases[j];
        const rect = c.getBoundingClientRect();
        if (rect.width >= 100 && rect.width <= 350 && Math.abs(rect.width - rect.height) <= 15) {
            try { return c.toDataURL("image/png"); } catch (e) {}
        }
    }
    return null;
}
"""

# 抖音二次安全验证弹层（2046）。命中任一可见节点即视为正在验证。
_SECOND_VERIFY_JS = """
() => {
    const vis = (e) => {
        if (!e) return false;
        const r = e.getBoundingClientRect();
        const s = getComputedStyle(e);
        return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none";
    };
    const sels = [
        "#uc-second-verify",
        ".second-verify-mask",
        "[class*='second_verify_mask']",
        "[class*='face_auth_mask']",
        ".vc-second-valid-container",
        ".vc-second-valid-mask",
    ];
    for (const sel of sels) {
        for (const el of document.querySelectorAll(sel)) if (vis(el)) return true;
    }
    return false;
}
"""

# 已扫码、等待手机确认（抖音页面有专门的“已扫码”头像/文案）
_SCANNED_JS = """
() => {
    const vis = (e) => {
        if (!e) return false;
        const r = e.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== "hidden";
    };
    const a = document.getElementById("douyin_login_comp_scan_code_avatar");
    const d = document.getElementById("douyin_login_comp_scan_code_avatar_desc_id");
    if ((a && vis(a)) || (d && vis(d))) return true;
    const t = document.body ? document.body.innerText : "";
    return /扫码成功|请在手机|手机上确认|上进行确认|确认登录|正在登录/.test(t);
}
"""

# 抖音个人页提取「昵称 + 抖音号」
_JS_IDENTITY = """
() => {
    const txt = document.body ? document.body.innerText : "";
    const m = txt.match(/抖音号[：:]\\s*([A-Za-z0-9_.\\-]+)/);
    const douyin_id = m ? m[1].trim() : "";
    let nickname = "";
    const h1 = document.querySelector('[data-e2e="user-detail"] h1, h1');
    if (h1) nickname = (h1.innerText || "").trim().split("\\n")[0];
    if (!nickname) {
        const lines = txt.split("\\n").map((s) => s.trim()).filter(Boolean);
        const fi = lines.indexOf("粉丝");
        if (fi >= 3) nickname = lines[fi - 3];
    }
    return { nickname: nickname, douyin_id: douyin_id };
}
"""


class CancelledError(Exception):
    pass


_guard = threading.Lock()
_sessions: dict[str, dict] = {}
_stop_flags: dict[str, threading.Event] = {}


def _new_state(account_id: str, **fields) -> dict:
    st = {
        "status": "starting",
        "message": "正在启动扫码环境…",
        "qrcode": "",
        "started_at": time.time(),
        "error": "",
    }
    st.update(fields)
    return st


def _public(st: dict) -> dict:
    return {
        "status": st["status"],
        "message": st["message"],
        "qrcode": st["qrcode"] if st["status"] == "waiting_scan" else "",
        "error": st["error"],
        "account": st.get("account"),
    }


def _set(aid: str, **fields) -> None:
    with _guard:
        st = _sessions.get(aid)
        if st is not None:
            st.update(fields)


def _is_stopped(aid: str) -> bool:
    flag = _stop_flags.get(aid)
    return bool(flag and flag.is_set())


def start(account_id: str) -> dict:
    """幂等启动：同账号已有活跃会话则直接返回其状态。"""
    with _guard:
        old = _sessions.get(account_id)
        if old and old["status"] in _ACTIVE_STATES:
            return {"ok": True, "resumed": True, **_public(old)}
        flag = threading.Event()
        _stop_flags[account_id] = flag
        st = _new_state(account_id, status="queuing", message="正在排队获取浏览器名额…")
        _sessions[account_id] = st
    threading.Thread(target=_session_worker, args=(account_id, flag), daemon=True).start()
    watchdog = threading.Timer(SESSION_TIMEOUT + 90, lambda: _hard_expire(account_id))
    watchdog.daemon = True
    watchdog.start()
    logger.info("[%s] 扫码会话已启动", account_id)
    return {"ok": True, "resumed": False, **_public(st)}


def status(account_id: str) -> dict:
    with _guard:
        st = _sessions.get(account_id)
        if not st:
            return {"status": "idle", "message": "", "qrcode": "", "error": ""}
        return _public(st)


def cancel(account_id: str) -> dict:
    with _guard:
        st = _sessions.get(account_id)
        if not st or st["status"] in ("success", "failed", "expired", "cancelled"):
            _sessions.pop(account_id, None)
            return {"ok": True, "message": "无进行中的扫码会话"}
        flag = _stop_flags.get(account_id)
    if flag:
        flag.set()
    for _ in range(30):
        time.sleep(0.1)
        with _guard:
            cur = _sessions.get(account_id)
            if not cur or cur["status"] not in _ACTIVE_STATES:
                break
    else:
        with _guard:
            cur = _sessions.get(account_id)
            if cur and cur["status"] in _ACTIVE_STATES:
                cur["status"] = "cancelled"
                cur["message"] = "已取消"
    logger.info("[%s] 扫码会话已取消", account_id)
    return {"ok": True, "message": "已取消"}


def submit_code(account_id: str, code: str) -> dict:
    """把用户输入的短信验证码交给登录线程去填。"""
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(code) < 4:
        return {"ok": False, "message": "验证码格式不对"}
    with _guard:
        st = _sessions.get(account_id)
        if not st or st.get("status") != "need_code":
            return {"ok": False, "message": "当前没有等待输入验证码的登录"}
        st["pending_code"] = code
        st["message"] = "正在校验验证码…"
    logger.info("[%s] 收到用户输入的验证码", account_id)
    return {"ok": True}


def _take_code(aid: str) -> str:
    with _guard:
        st = _sessions.get(aid)
        if not st:
            return ""
        code = st.get("pending_code") or ""
        if code:
            st["pending_code"] = ""
        return code


def _hard_expire(aid: str) -> None:
    flag = _stop_flags.get(aid)
    if flag:
        flag.set()
    with _guard:
        st = _sessions.get(aid)
        if st and st["status"] in _ACTIVE_STATES:
            st.update(status="expired", message="扫码会话超时，请重新发起扫码", qrcode="")
            logger.warning("[%s] 扫码会话触发硬超时保护", aid)


def _launch_browser(pw):
    """Linux 上优先 Xvfb 有头内核（风控识别率低），否则无头回退。"""
    import shutil

    common = dict(
        args=[
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--disable-blink-features=AutomationControlled",
            "--disable-extensions",
            "--disable-software-rasterizer",
            "--renderer-process-limit=2",
            "--no-zygote",
            "--mute-audio",
        ],
        ignore_default_args=["--enable-automation"],
    )
    if settings.HEADLESS:
        # 无头模式：直接无头启动（服务器没有桌面时用这个）
        return pw.chromium.launch(headless=True, **common), None
    if shutil.which("Xvfb"):
        for _ in range(4):
            display = f":{random.randint(90, 180)}"
            try:
                xproc = subprocess.Popen(
                    ["Xvfb", display, "-screen", "0", "1280x800x24", "-nolisten", "tcp"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                time.sleep(0.8)
                if xproc.poll() is not None:
                    continue
                try:
                    import os

                    browser = pw.chromium.launch(
                        headless=False, env={**os.environ, "DISPLAY": display}, **common
                    )
                    return browser, xproc
                except Exception:
                    xproc.terminate()
            except Exception:
                continue
    return pw.chromium.launch(headless=True, **common), None


def _session_worker(aid: str, stop_flag: threading.Event) -> None:
    pw = browser = xvfb_proc = None
    try:
        if not _slots.acquire(timeout=120):
            raise RuntimeError("浏览器会话池已满，请稍后再试")
        if _is_stopped(aid):
            raise CancelledError()

        _set(aid, status="starting", message="正在打开抖音登录页…")
        pw = sync_playwright().start()
        browser, xvfb_proc = _launch_browser(pw)
        chrome_major = (browser.version or "").split(".")[0] or "124"
        context = browser.new_context(
            viewport={"width": 1366, "height": 900},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                f"(KHTML, like Gecko) Chrome/{chrome_major}.0.0.0 Safari/537.36"
            ),
            locale="zh-CN",
            timezone_id=settings.TZ,
            ignore_https_errors=True,
        )
        context.add_init_script(_WEBGL_SPOOF)
        page = context.new_page()
        try:
            from playwright_stealth import Stealth

            Stealth().apply_stealth_sync(page)
        except Exception:
            pass

        page.goto(CHAT_URL, timeout=60000, wait_until="domcontentloaded")
        page.wait_for_timeout(3000)

        # 预点击：收面板残留 → 切「扫码登录」→ 点二维码容器
        try:
            page.locator(
                "#douyin_login_comp_flat_panel > div > div:nth-child(2) > div > div:nth-child(4) > p"
            ).click(timeout=1500)
        except Exception:
            pass
        try:
            page.get_by_text("扫码登录").first.click(timeout=1500)
        except Exception:
            pass
        page.wait_for_timeout(1000)
        try:
            page.locator("#animate_qrcode_container").first.click(timeout=1500)
        except Exception:
            pass
        page.wait_for_timeout(2000)

        qr_data = _wait_and_extract_qrcode(page)
        if not qr_data:
            raise RuntimeError("未能从页面提取到登录二维码，请稍后重试")
        _set(aid, status="waiting_scan", message="请使用抖音 App 扫码登录", qrcode=qr_data)

        deadline = time.time() + SESSION_TIMEOUT
        refresh_count = 0
        verify_seen = False
        verify_passed_at = None
        scanned_notified = False
        polls = 0
        while time.time() < deadline:
            if _is_stopped(aid):
                raise CancelledError()
            cookies = context.cookies("https://www.douyin.com")
            if any(c.get("name") in _LOGIN_COOKIE_NAMES and c.get("value") for c in cookies):
                ident = _read_identity(context)
                _save_state(context, aid, ident)
                acc = None
                message = "登录成功！已保存登录态"
                if ident.get("douyin_id"):
                    try:
                        acc = accounts.upsert_login_account(ident["douyin_id"], ident.get("nickname") or "")
                        accounts.adopt_login_state(aid, acc["id"])
                        try:  # 新账号立刻参与定时，无需重启
                            from . import scheduler

                            scheduler.rebuild()
                        except Exception as exc:
                            logger.warning("重建定时任务失败：%s", exc)
                        message = f"登录成功：{acc.get('nickname') or acc['id']}（抖音号 {acc['douyin_id']}）"
                    except Exception as exc:  # 不影响登录态本身
                        logger.warning("[%s] 登记账号失败：%s", aid, exc)
                        message = f"登录成功，但登记账号失败：{exc}"
                else:
                    message = "登录成功，但未能读取抖音号；请到账号页点「重新扫码」再试一次"
                _set(aid, status="success", message=message, account=acc)
                logger.info("[%s] 扫码登录成功：%s", aid, message)
                return

            # 验证码提交后长时间没拿到登录 Cookie → 不再干等，直接说清楚
            if verify_passed_at and time.time() - verify_passed_at > 60:
                _dump_debug(page, aid, "no_cookie_after_verify")
                raise RuntimeError("验证已提交，但抖音没有放行这次登录（可能被风控），请重新发起扫码")

            polls += 1
            if polls % 10 == 0:
                names = ",".join(sorted({c.get("name", "") for c in cookies if c.get("name")}))
                logger.info("[%s] 等待扫码确认中，当前 Cookie：%s", aid, names or "无")
            if polls % 4 == 0:
                try:  # 留一张实时截图，卡住时可直接看页面长什么样
                    page.screenshot(path=str(settings.account_dir(aid) / "login_live.png"), timeout=5000)
                except Exception:
                    pass

            # 1) 二次安全验证（抖音风控 2046）：自动走短信验证，网页里输入验证码，不用重新扫码
            if _has_second_verify(page):
                verify_passed_at = None
                if not verify_seen:
                    verify_seen = True
                    logger.info("[%s] 检测到二次安全验证页面", aid)
                    _dump_debug(page, aid, "verify")
                    _log_visible_controls(page, aid)
                    _click_text(page, ["接收短信验证码", "短信验证", "验证码验证", "使用短信验证", "使用手机验证码"])
                    page.wait_for_timeout(1200)
                    has_input = _has_code_input(page)
                    sent = _click_text(page, ["获取验证码", "发送验证码", "获取短信验证码", "重新获取"])
                    if sent or has_input:
                        prefix = "验证码已发送到绑定手机，" if sent else ""
                        _set(aid, status="need_code", message=f"抖音要求安全验证：{prefix}请输入手机收到的 6 位验证码")
                        logger.info("[%s] 二次验证：已尝试发送短信验证码=%s，有验证码输入框=%s", aid, sent, has_input)
                    else:
                        _set(
                            aid,
                            status="waiting_verify",
                            message="抖音要求安全验证：请在手机上按提示完成验证（通过后会自动登录，不需要重新扫码）",
                        )
                        logger.info("[%s] 二次验证：未找到短信入口，等待手机端完成", aid)
                code = _take_code(aid)
                if code:
                    ok = _fill_code(page, code)
                    if ok:
                        page.wait_for_timeout(5000)
                        try:
                            ck = sorted({c.get("name", "") for c in context.cookies() if c.get("name")})
                            logger.info("[%s] 提交验证码后 URL=%s cookies=%s", aid, page.url, ",".join(ck))
                        except Exception:
                            pass
                        if _has_second_verify(page):
                            _set(aid, status="need_code", message="验证码没通过或没提交成功，请重新输入")
                            logger.info("[%s] 验证码提交后验证页仍在", aid)
                            _log_visible_controls(page, aid)
                            _dump_debug(page, aid, "after_code_fail")
                        else:
                            verify_passed_at = time.time()
                            _set(aid, status="waiting_verify", message="验证码已通过，正在登录…")
                            logger.info("[%s] 验证码提交后验证页已消失", aid)
                            _dump_debug(page, aid, "after_code_ok")
                    else:
                        _set(aid, status="need_code", message="没找到验证码输入框，请重新输入")
                        logger.info("[%s] 提交验证码失败：没找到输入框", aid)
                page.wait_for_timeout(1500)
                continue

            # 2) 已扫码、等待手机确认
            if not scanned_notified and _is_scanned(page):
                scanned_notified = True
                _set(aid, message="已扫码，请在手机上确认登录")
                logger.info("[%s] 已扫码，等待手机确认", aid)

            if _qr_expired(page):
                refresh_count += 1
                if refresh_count > QR_REFRESH_LIMIT:
                    raise RuntimeError("二维码刷新次数过多，请重新发起扫码")
                logger.info("[%s] 二维码已过期，第 %s 次自动刷新", aid, refresh_count)
                _click_qr_refresh(page)
                page.wait_for_timeout(2500)
                qr_data = _wait_and_extract_qrcode(page, timeout_ms=30000)
                if qr_data:
                    _set(aid, qrcode=qr_data, message=f"二维码已自动刷新（第 {refresh_count} 次），请重新扫码")

            page.wait_for_timeout(1500)

        _set(aid, status="expired", message="扫码超时，请重新发起扫码", qrcode="")
        logger.info("[%s] 扫码会话超时结束", aid)

    except CancelledError:
        _set(aid, status="cancelled", message="已取消", qrcode="")
    except Exception as exc:
        msg = str(exc)[:200]
        _set(aid, status="failed", message="扫码会话异常", error=msg, qrcode="")
        logger.warning("[%s] 扫码会话异常：%s", aid, msg)
    finally:
        if browser:
            try:
                browser.close()
            except Exception:
                pass
        if pw:
            try:
                pw.stop()
            except Exception:
                pass
        if xvfb_proc:
            try:
                xvfb_proc.terminate()
            except Exception:
                pass
        try:
            _slots.release()
        except Exception:
            pass
        _stop_flags.pop(aid, None)
        threading.Timer(120, lambda: _sessions.pop(aid, None)).start()


def _js_click_first(page, texts: list[str]) -> bool:
    for t in texts:
        try:
            loc = page.get_by_text(t, exact=False)
            if loc.count():
                loc.first.evaluate("el => el.click()")
                return True
        except Exception:
            continue
    return False


def _iter_pages(page):
    """页面本身 + 所有子 iframe（二次验证组件可能在 iframe 里）。"""
    yield page
    try:
        for frame in page.frames:
            if frame != page.main_frame:
                yield frame
    except Exception:
        return


def _click_text(page, texts: list[str], exact: bool = False) -> bool:
    """在所有页面/iframe 里找可见文字并点击。"""
    for ctx in _iter_pages(page):
        for t in texts:
            try:
                loc = ctx.get_by_text(t, exact=exact)
                for i in range(min(loc.count(), 3)):
                    el = loc.nth(i)
                    if el.is_visible():
                        el.click(timeout=2500)
                        return True
            except Exception:
                continue
    return False


_VERIFY_SCOPE_SELECTORS = [
    "#uc-second-verify",
    "[class*='second_verify_mask']",
    "[class*='face_auth_mask']",
    ".vc-second-valid-container",
    ".vc-second-valid-mask",
]
_SUBMIT_WORDS = ("验证", "确认", "确定", "提交", "下一步", "完成", "登录")


def _verify_scope(ctx):
    """二次验证弹层里最外层的可见容器；不在验证流程时返回 None。"""
    for sel in _VERIFY_SCOPE_SELECTORS:
        try:
            loc = ctx.locator(sel)
            for i in range(min(loc.count(), 3)):
                el = loc.nth(i)
                if el.is_visible():
                    return el
        except Exception:
            continue
    return None


def _find_code_input(ctx):
    """在验证弹层（没有则整页）里找验证码输入框。"""
    scope = _verify_scope(ctx) or ctx
    try:
        inputs = scope.locator("input")
        n = inputs.count()
    except Exception:
        return None
    for i in range(min(n, 20)):
        el = inputs.nth(i)
        try:
            if not el.is_visible():
                continue
            typ = (el.get_attribute("type") or "").lower()
            im = (el.get_attribute("inputmode") or "").lower()
            ml = el.get_attribute("maxlength") or ""
            nm = (el.get_attribute("name") or "").lower()
            ph = el.get_attribute("placeholder") or ""
            if typ == "tel" or im == "numeric" or "code" in nm or "验证码" in ph:
                return el
            if ml.isdigit() and 4 <= int(ml) <= 6:
                return el
        except Exception:
            continue
    return None


def _has_code_input(page) -> bool:
    for ctx in _iter_pages(page):
        if _find_code_input(ctx):
            return True
    return False


def _fill_code(page, code: str) -> bool:
    """把验证码填进二次验证页面的输入框，并点它所在弹层里的提交按钮。"""
    for ctx in _iter_pages(page):
        el = _find_code_input(ctx)
        if el is None:
            continue
        try:
            el.click(timeout=1500)
        except Exception:
            pass
        try:
            el.fill(str(code), timeout=3000)
        except Exception:
            continue
        page.wait_for_timeout(350)  # 等 React 收到 onChange、按钮解除 disabled
        scope = _verify_scope(ctx) or ctx
        best = None
        best_rank = 99
        try:
            btns = scope.locator(
                "button, [role='button'], a, div[class*='uc-ui-button'], "
                "span[class*='uc-ui-button'], div[class*='btn'], span[class*='btn']"
            )
            for i in range(min(btns.count(), 40)):
                b = btns.nth(i)
                if not b.is_visible():
                    continue
                txt = (b.inner_text() or "").strip()
                if not txt or len(txt) > 8:
                    continue
                if any(x in txt for x in ("获取", "发送", "重新", "取消", "返回", "关闭")):
                    continue
                cls = b.get_attribute("class") or ""
                if "disabled" in cls:
                    continue
                if txt in ("验证", "确认", "确定", "提交", "完成", "Verify", "下一步"):
                    rank = 0
                elif any(w in txt for w in _SUBMIT_WORDS):
                    rank = 1
                else:
                    continue
                if rank < best_rank:
                    best, best_rank = b, rank
                    if rank == 0:
                        break
        except Exception:
            pass
        if best is not None:
            try:
                best.click(timeout=2500)
                return True
            except Exception:
                pass
        try:
            el.press("Enter")
            return True
        except Exception:
            pass
        return False
    return False


def _dump_debug(page, aid: str, tag: str) -> None:
    """把当前的登录页面截图 + HTML 存到账号目录，方便排查验证码卡住。"""
    try:
        d = settings.account_dir(aid)
        (d / f"login_debug_{tag}.html").write_text(page.content(), encoding="utf-8")
        page.screenshot(path=str(d / f"login_debug_{tag}.png"), timeout=8000)
        logger.info("[%s] 已保存登录诊断文件：%s", aid, tag)
    except Exception as exc:
        logger.debug("保存登录诊断失败：%s", exc)


def _log_visible_controls(page, aid: str) -> None:
    """记录验证页面上可见的输入框/按钮，便于判断验证码填到了哪里。"""
    try:
        info = page.evaluate(
            """
            () => {
                const vis = (e) => {
                    const r = e.getBoundingClientRect();
                    return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== "hidden";
                };
                return [...document.querySelectorAll("input,button,a")]
                    .filter(vis)
                    .slice(0, 40)
                    .map((e) => ({
                        tag: e.tagName,
                        id: e.id || "",
                        cls: String(e.className || "").slice(0, 60),
                        type: e.getAttribute("type") || "",
                        ph: e.getAttribute("placeholder") || "",
                        txt: (e.innerText || "").trim().slice(0, 20),
                    }));
            }
            """
        )
        logger.info("[%s] 验证页可见控件：%s", aid, info)
    except Exception as exc:
        logger.debug("读取验证页控件失败：%s", exc)


def _has_second_verify(page) -> bool:
    try:
        return bool(page.evaluate(_SECOND_VERIFY_JS))
    except Exception:
        return False


def _is_scanned(page) -> bool:
    try:
        return bool(page.evaluate(_SCANNED_JS))
    except Exception:
        return False


def _extract_face_qr(page) -> str | None:
    try:
        data = page.evaluate(_FACE_QR_JS)
        return data if data and data.startswith("data:image") else None
    except Exception:
        return None


def _wait_and_extract_qrcode(page, timeout_ms: int = 45000) -> str | None:
    deadline = time.time() + timeout_ms / 1000
    src = ""
    while time.time() < deadline:
        for sel in _QR_SELECTORS:
            try:
                loc = page.locator(sel)
                if loc.count():
                    first = loc.first
                    if first.is_visible():
                        candidate = first.get_attribute("src") or ""
                        if len(candidate) > 50:
                            src = candidate
                            break
            except Exception:
                continue
        if src:
            break
        # iframe 兜底
        for frame in page.frames:
            if frame == page.main_frame:
                continue
            for sel in _QR_SELECTORS:
                try:
                    loc = frame.locator(sel)
                    if loc.count() and loc.first.is_visible():
                        candidate = loc.first.get_attribute("src") or ""
                        if len(candidate) > 50:
                            src = candidate
                            break
                except Exception:
                    continue
            if src:
                break
        if src:
            break
        page.wait_for_timeout(800)

    if src.startswith("data:image"):
        return src
    if src.startswith("http"):
        try:
            resp = requests.get(src, timeout=8)
            return "data:image/png;base64," + base64.b64encode(resp.content).decode()
        except Exception:
            pass
    if src:
        return f"data:image/png;base64,{src}"
    # 保底：整页截图（用户至少能看到登录框）
    for _ in range(2):
        try:
            shot = page.screenshot(timeout=8000)
            return "data:image/png;base64," + base64.b64encode(shot).decode()
        except Exception:
            try:
                page.wait_for_timeout(1500)
            except Exception:
                break
    return None


def _qr_expired(page) -> bool:
    # 优先看抖音自己的「二维码已过期」节点，避免把页面上的普通“刷新”误判成过期
    try:
        hit = page.evaluate(
            """
            () => {
                const vis = (e) => {
                    if (!e) return false;
                    const r = e.getBoundingClientRect();
                    return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== "hidden";
                };
                const el = document.getElementById("douyin_login_comp_scan_code_qrcode_expired");
                if (el && vis(el)) return true;
                const t = document.body ? document.body.innerText : "";
                return /二维码已过期|二维码已失效/.test(t);
            }
            """
        )
        return bool(hit)
    except Exception:
        return False


def _click_qr_refresh(page) -> None:
    for sel in ["#animate_qrcode_container", 'div[class*="qrcode"]', 'div[class*="refresh"]']:
        try:
            loc = page.locator(sel)
            if loc.count() and loc.first.is_visible():
                loc.first.click(timeout=3000)
                return
        except Exception:
            continue
    try:
        page.reload(wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
    except Exception:
        pass


def _save_state(context, account_id: str, ident: dict | None = None) -> None:
    state_path = settings.account_dir(account_id) / settings.STATE_FILE
    raw = context.storage_state()
    if isinstance(raw, dict):
        raw.setdefault("cookies", [])
        raw.setdefault("origins", [])
    atomic_write_json(state_path, raw)
    meta = {"saved_at": time.time(), "account_id": account_id}
    if ident:
        meta["nickname"] = ident.get("nickname") or ""
        meta["douyin_id"] = ident.get("douyin_id") or ""
    atomic_write_json(settings.account_dir(account_id) / "state_meta.json", meta)
    logger.info("[%s] 登录态已保存到 %s", account_id, state_path)


def _read_identity(context) -> dict:
    """打开抖音个人页，读出当前登录账号的昵称与抖音号。失败返回 {}。"""
    page = None
    try:
        page = context.new_page()
        page.goto(PROFILE_URL, timeout=45000, wait_until="domcontentloaded")
        deadline = time.time() + 25
        while time.time() < deadline:
            try:
                info = page.evaluate(_JS_IDENTITY) or {}
            except Exception:
                info = {}
            if info.get("douyin_id"):
                return {
                    "nickname": (info.get("nickname") or "").strip(),
                    "douyin_id": (info.get("douyin_id") or "").strip(),
                }
            page.wait_for_timeout(1200)
        logger.warning("未能从个人页读取到抖音号")
        return {}
    except Exception as exc:
        logger.warning("读取账号信息失败：%s", exc)
        return {}
    finally:
        try:
            if page:
                page.close()
        except Exception:
            pass
