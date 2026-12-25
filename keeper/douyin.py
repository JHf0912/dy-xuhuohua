"""抖音网页版操作层：登录态检查 / 火花好友同步 / 发送消息。

所有 DOM 选择器集中在顶部常量区，抖音改版时只需改这里。
解析失败不抛异常——返回空结果并记录诊断日志，由调用方决定重试。
"""
from __future__ import annotations

import re
import time

from . import settings
from .logger import get_logger
from .store import atomic_write_json, read_json

logger = get_logger("douyin")

HOME_URL = "https://www.douyin.com/"
CHAT_URL = "https://www.douyin.com/chat?isPopup=1"
CREATOR_CHAT_API = "https://creator.douyin.com/creator-micro/data/following/chat"

# 登录成功判定 Cookie 变体（抖音各端下发名称不同）
LOGIN_COOKIE_NAMES = {"sessionid", "sessionid_ss", "sid_tt", "sid_guard", "uid_tt"}

# ---- 选择器常量（抖音改版改这里）----
SEL_MESSAGE_INPUT = [
    '[contenteditable="true"]',
    'textarea[placeholder*="发消息"]',
    '[class*="chat-input"] [contenteditable="true"]',
]
SEL_SEARCH_BOX = [
    'input[placeholder*="搜索"]',
    '[class*="search"] input',
]
SEL_CHAT_ITEMS = [
    '[class*="conversation"]',
    '[class*="chat-item"]',
    '[class*="session-item"]',
]

_DAY_RE = re.compile(r"(\d{1,3})\s*天")
_SPARK_RE = re.compile(r"火花|🔥")
_SPARK_DAYS_RE = re.compile(r"火花[^0-9]{0,6}(\d{1,3})")
_TIME_LINE_RE = re.compile(r"^\d{1,2}:\d{2}$")
_BARE_NUM_RE = re.compile(r"^\d{2,3}$")
_BARE_NUM_LOOSE_RE = re.compile(r"^\d{1,3}$")
_FIRE_CLS_RE = re.compile(r"spark|streak|flame|fire", re.I)
# 火花徽章除「数字天数」外还有两种状态文字：
# - 重燃中 1/3：火花断了、正在重燃（连续聊满 N 天可恢复）
# - 6 天后消失：火花尚未熄灭，但已进入倒计时
_REKINDLE_RE = re.compile(r"重燃中\s*(\d+)\s*/\s*(\d+)")
_EXPIRING_RE = re.compile(r"(\d{1,3})\s*天后消失")

# 读屏标签打开后，抖音会给会话行补充 aria-label（如「侯，火花392天」），
# 这是最可靠的信号；关闭时天数往往只剩一个裸数字，需要配合火花图标类名判断。
_JS_ENABLE_SCREEN_READER = r"""
() => {
  const els = [...document.querySelectorAll('div,span,li,button,p,a')];
  const el = els.find(e => {
    const t = (e.innerText || '').trim();
    return (t === '读屏标签' || t.includes('开启读屏标签')) && e.offsetWidth > 0;
  });
  if (el) { try { el.click(); return true; } catch (err) { return false; } }
  return false;
}
"""

_JS_COLLECT_ROWS = r"""
() => {
  const out = [];
  const seen = new Set();
  const grab = (el) => {
    const text = el.innerText || '';
    const lines = text.split('\n').map(s => s.trim()).filter(s => s && s.length <= 40).slice(0, 8);
    const aria = (el.getAttribute('aria-label') || '') + ' ' +
      [...el.querySelectorAll('[aria-label]')].slice(0, 20).map(e => e.getAttribute('aria-label')).join(' ');
    const title = el.getAttribute('title') || '';
    const fireCls = [...el.querySelectorAll('[class*="spark" i], [class*="streak" i], [class*="flame" i], [class*="fire" i]')]
      .slice(0, 20).map(e => (typeof e.className === 'string' ? e.className : '')).join(' ');
    const key = text.slice(0, 120) + '|' + aria.slice(0, 80) + '|' + fireCls.slice(0, 80);
    if (key.length < 4 || seen.has(key)) return;
    seen.add(key);
    out.push({ lines, aria, title, cls: fireCls });
  };
  // 会话项容器（一个会话一个 wrapper）；不要用宽泛的 [class*="conversation"]，
  // 否则会抓到多层父容器，把多个会话的文本糊成一行、导致姓名/天数错乱。
  const sel = '[class*="ConversationItemwrapper"], [class*="conversation-item"], [class*="chat-item"], [class*="session-item"], [class*="contact-item"]';
  for (const el of document.querySelectorAll(sel)) { if (out.length > 300) break; grab(el); }
  if (!out.length) {
    for (const el of document.querySelectorAll('li')) { if (out.length > 300) break; grab(el); }
  }
  return out;
}
"""

# 会话列表滚动：逐步下滑，把懒加载的历史会话也渲染出来（否则只能看到首屏几个）
_JS_SCROLL_CHAT = r"""
() => {
  let el = document.querySelector('[class*="ConversationListwrapper"]');
  if (!el) {
    for (const cand of document.querySelectorAll('div,ul,section')) {
      if (cand.scrollHeight > cand.clientHeight + 40 && cand.clientHeight > 150) {
        if (!el || cand.scrollHeight > el.scrollHeight) el = cand;
      }
    }
  }
  if (!el) return { ok: false };
  const before = el.scrollTop;
  el.scrollTop = Math.min(el.scrollHeight, el.scrollTop + Math.max(200, el.clientHeight * 0.9));
  return { ok: true, before, after: el.scrollTop, sh: el.scrollHeight, ch: el.clientHeight };
}
"""


def parse_rows(rows: list[dict]) -> list[dict]:
    """把页面行数据解析成火花好友列表（纯函数，可单测）。

    每行信号优先级：
    1. aria/title 里的「火花 N」或「N天」
    2. 文字状态：「重燃中 x/3」（state=rekindling）、「N天后消失」（state=expiring）
    3. 行内文本「N天」（行内任意位置有火花/🔥文字才认）
    4. 火花图标类名 + 行首裸数字（issue #1 的 Docker 页面形态）
    没有火花信号的行一律丢弃——宁可漏，不可给无关会话发消息。

    返回项：{name, spark(天，状态类为0), state(active/rekindling/expiring), label(徽章原文)}
    """
    found: list[dict] = []
    seen: set[str] = set()

    for row in rows:
        lines = [str(x).strip() for x in row.get("lines", []) if str(x).strip()]
        aria = row.get("aria") or ""
        title = row.get("title") or ""
        cls = row.get("cls") or ""
        hay = " ".join([aria, title, *lines])

        days = None
        state = None
        label = ""
        m = _SPARK_DAYS_RE.search(aria + " " + title) or _DAY_RE.search(aria + " " + title)
        if m:
            days = int(m.group(1))
            state = "active"
            label = m.group(0).strip()
        else:
            m = _REKINDLE_RE.search(hay)
            if m:
                state = "rekindling"
                days = 0
                label = m.group(0).strip()
            else:
                m = _EXPIRING_RE.search(hay)
                if m:
                    state = "expiring"
                    days = 0
                    label = m.group(0).strip()
                else:
                    has_fire_text = bool(_SPARK_RE.search(hay))
                    has_fire_cls = bool(_FIRE_CLS_RE.search(cls))
                    if has_fire_text:
                        m = _DAY_RE.search(hay)
                        if m:
                            days = int(m.group(1))
                        else:
                            for line in lines:  # 「火花 392」（无天字）或裸数字
                                if _BARE_NUM_RE.match(line):
                                    days = int(line)
                                    break
                        if days is None:
                            for line in lines:  # 「火花 392」（无天字）或裸数字（含 1 位：王导 5）
                                if _BARE_NUM_LOOSE_RE.match(line):
                                    days = int(line)
                                    break
                        if days is not None:
                            state = "active"
                            label = f"火花{days}天"
                    elif has_fire_cls:
                        for line in lines:
                            if _BARE_NUM_LOOSE_RE.match(line):
                                days = int(line)
                                break
                        if days is not None:
                            state = "active"
                            label = f"火花{days}天"
        if state is None or days is None:
            continue

        name = _extract_name(lines, aria)
        if not name:
            continue
        if name in seen:
            continue
        seen.add(name)
        found.append({"name": name, "spark": days, "state": state, "label": label})
    return found


def _extract_name(lines: list[str], aria: str) -> str:
    """行内取名字：第一个像昵称的行；行首优先，跳过时间/天数/消息形态。"""
    candidates = list(lines)
    m = re.search(r"^([^，,：:]{1,20})[，,].*火花", aria)
    if m:
        candidates.insert(0, m.group(1).strip())
    for line in candidates:
        t = line.strip()
        if not t or _TIME_LINE_RE.match(t) or _BARE_NUM_LOOSE_RE.match(t):
            continue
        if t.startswith("[") and t.endswith("]"):
            continue
        if _REKINDLE_RE.search(t) or _EXPIRING_RE.search(t):
            continue
        if t.startswith(("分享", "在线", "离线")):
            continue
        if "：" in t or ":" in t:
            continue
        return t
    m = re.match(r"^([^，,：:]{1,20})", aria)
    return m.group(1).strip() if m else ""


def check_logged_in(page) -> bool:
    """当前页面是否处于登录态（多 Cookie 变体判定）。"""
    try:
        cookies = page.context.cookies()
        if any(c.get("name") in LOGIN_COOKIE_NAMES and c.get("value") for c in cookies):
            return True
    except Exception:
        pass
    try:
        # 有头像 / 无登录按钮
        if page.query_selector('img[alt*="头像"], [class*="avatar"]') and not page.query_selector(
            'button:has-text("登录")'
        ):
            return True
    except Exception:
        pass
    return False


def sync_streak_friends(page, account_id: str) -> list[dict]:
    """同步火花好友列表：网页解析为主，创作者接口兜底。"""
    found: list[dict] = []

    # 方案一：聊天页 DOM 解析（先尝试打开读屏标签，信号更全）
    try:
        page.goto(CHAT_URL, wait_until="domcontentloaded", timeout=60000)
        time.sleep(4)
        try:
            if page.evaluate(_JS_ENABLE_SCREEN_READER):
                logger.info("已尝试开启读屏标签，等待页面刷新…")
                page.wait_for_timeout(2000)
        except Exception as exc:
            logger.debug("读屏标签开关跳过：%s", exc)
        all_rows: list[dict] = []
        seen: set[str] = set()

        def grab() -> int:
            rows = page.evaluate(_JS_COLLECT_ROWS) or []
            for r in rows:
                key = "|".join(r.get("lines", [])[:4]) + "|" + (r.get("aria") or "")[:40]
                if key not in seen:
                    seen.add(key)
                    all_rows.append(r)
            return len(all_rows)

        # 等首屏：轮询到数量稳定为止（读屏开关会重载页面，列表是慢慢填充的，不能一看到 1 条就停）
        last_n = -1
        stable = 0
        for _ in range(30):
            page.wait_for_timeout(1000)
            grab()
            n = len(all_rows)
            if n == last_n and n > 0:
                stable += 1
            else:
                stable = 0
            last_n = n
            if stable >= 2:
                break

        # 滚动 + 等懒加载：抖音是无限列表，滚到底之后还会分批追加，必须继续滚到不再增长
        idle = 0
        for _ in range(200):
            st = page.evaluate(_JS_SCROLL_CHAT) or {}
            page.wait_for_timeout(1100)
            n_before = len(all_rows)
            grab()
            got_new = len(all_rows) > n_before
            at_end = (not st.get("ok")) or st.get("after") == st.get("before")
            if at_end and not got_new:
                idle += 1
                if idle >= 6:
                    break
            else:
                idle = 0

        found = parse_rows(all_rows)
        if found:
            logger.info("聊天页解析到 %d 个火花好友（原始 %d 行）", len(found), len(all_rows))
    except Exception as exc:
        logger.warning("聊天页解析失败：%s", exc)

    # 方案二：创作者接口兜底
    if not found:
        try:
            resp = page.request.get(CREATOR_CHAT_API, timeout=20000)
            data = resp.json()
            convs = data.get("data") or data.get("conversations") or data.get("list") or []
            for c in convs:
                name = (c.get("nickname") or c.get("name") or "").strip()
                days = c.get("streak") or c.get("streak_days") or c.get("spark") or 0
                if name:
                    found.append({"name": name, "spark": int(days or 0)})
            if found:
                logger.info("创作者接口返回 %d 个会话", len(found))
        except Exception as exc:
            logger.warning("创作者接口兜底失败：%s", exc)

    if not found:
        _dump_diagnose(page)
        logger.warning("未解析到任何火花好友，请确认登录态与抖音页面结构")

    # 与本地缓存合并（保留勾选状态，按昵称匹配）
    cache = read_json(settings.account_dir(account_id) / settings.FRIENDS_FILE, default={"friends": []})
    old = cache.get("friends", []) if isinstance(cache, dict) else []
    old = cache.get("friends", []) if isinstance(cache, dict) else []
    old_map = {f.get("name"): f for f in old}

    # 防止这一次只抓到半截列表就把完整名单覆盖没了：比上次少就沿用上次缺失的条目
    if found and old and len(found) < len(old):
        logger.warning("本次只解析到 %d 个，少于上次 %d 个，疑似同步不完整——用上次结果补齐", len(found), len(old))
        have = {f["name"] for f in found}
        for of in old:
            if of.get("name") and of["name"] not in have:
                found.append({
                    "name": of["name"],
                    "spark": of.get("spark_days", 0),
                    "state": of.get("spark_state", "active"),
                    "label": of.get("spark_label", ""),
                })

    merged = []
    for f in found:
        name = f["name"]
        prev = old_map.get(name, {})
        is_spark = f.get("spark", 0) > 0 or f.get("state") in ("rekindling", "expiring")
        merged.append(
            {
                "name": name,
                "spark_days": f.get("spark", 0),
                "spark_state": f.get("state", "active"),
                "spark_label": f.get("label", ""),
                "selected": bool(prev.get("selected", is_spark)),
            }
        )
    atomic_write_json(settings.account_dir(account_id) / settings.FRIENDS_FILE, {"friends": merged, "synced_at": time.time()})
    n_active = sum(1 for f in merged if f.get("spark_state") == "active")
    n_rekindle = sum(1 for f in merged if f.get("spark_state") == "rekindling")
    n_expiring = sum(1 for f in merged if f.get("spark_state") == "expiring")
    logger.info(
        "账号 %s 同步好友完成：%d 个（正常火花 %d、重燃中 %d、倒计时 %d）",
        account_id, len(merged), n_active, n_rekindle, n_expiring,
    )
    return merged


def _dump_diagnose(page) -> None:
    try:
        text = page.evaluate("() => document.body ? document.body.innerText.slice(0, 800) : ''")
        logger.warning("页面诊断片段：%s", (text or "").replace("\n", " | ")[:800])
    except Exception:
        pass


_JS_FIND_CONVERSATION = r"""
(name) => {
  // 不依赖具体 CSS 类名（抖音会改版/AB）：按名字在左侧会话面板里找最像「一行」的区域
  const cands = [];
  for (const el of document.querySelectorAll('div,li,a')) {
    const t = (el.innerText || '').trim();
    if (!t.includes(name)) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 120 || r.height < 30 || r.height > 150 || r.left > 470) continue;
    if (r.top < 70 || r.bottom > window.innerHeight - 70) continue;  // 必须在可视区，否则点了也没用
    if (t.length > 80) continue;
    cands.push({ x: r.left + r.width / 2, y: r.top + r.height / 2, area: r.width * r.height });
  }
  if (!cands.length) return null;
  cands.sort((a, b) => a.area - b.area);
  return { x: cands[0].x, y: cands[0].y };
}
"""

_JS_SEARCH_SEND_BUTTON = r"""
(name) => {
  const items = [...document.querySelectorAll('[class*="SearchPanelitembox"], [class*="SearchPanelitem"]')];
  for (const it of items) {
    if (!(it.innerText || '').includes(name)) continue;
    for (const el of it.querySelectorAll('button,div,span,a')) {
      if ((el.innerText || '').trim() !== '发消息') continue;
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
    }
  }
  for (const el of document.querySelectorAll('button,div,span,a')) {
    if ((el.innerText || '').trim() !== '发消息') continue;
    const r = el.getBoundingClientRect();
    if (r.width > 0 && r.height > 0 && r.top < 420 && r.left < 470) {
      return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
    }
  }
  return null;
}
"""

_JS_RESET_LIST_SCROLL = r"""
() => {
  const el = document.querySelector('[class*="ConversationListwrapper"]');
  if (el) el.scrollTop = 0;
  return !!el;
}
"""

_JS_CANCEL_SEARCH = r"""
() => {
  let best = null;
  for (const el of document.querySelectorAll('div,span,button,a')) {
    if ((el.innerText || '').trim() !== '取消') continue;
    const r = el.getBoundingClientRect();
    if (!(r.width > 0 && r.height > 0 && r.top < 80 && r.left < 470)) continue;
    const area = r.width * r.height;
    if (!best || area < best.area) best = { x: r.left + r.width / 2, y: r.top + r.height / 2, area };
  }
  return best ? { x: best.x, y: best.y } : null;
}
"""

_JS_FIND_TEXT_ITEM = r"""
(name) => {
  let best = null;
  for (const el of document.querySelectorAll('li,div,span')) {
    const t = (el.innerText || '').trim();
    if (t && t.includes(name) && t.length <= 60 && el.offsetWidth > 0 && el.offsetHeight > 0) {
      const r = el.getBoundingClientRect();
      if (r.left < 420 && (!best || r.width * r.height < best.area)) {
        best = { x: r.left + r.width / 2, y: r.top + r.height / 2, area: r.width * r.height };
      }
    }
  }
  return best ? { x: best.x, y: best.y } : null;
}
"""

_JS_HAS_MSG_INPUT = r"""
() => {
  const e = document.querySelector('[contenteditable="true"]');
  return !!(e && e.offsetWidth > 0 && e.offsetHeight > 0);
}
"""

_JS_EDITOR_TEXT = r"""
() => {
  const e = document.querySelector('[contenteditable="true"]');
  return e ? (e.innerText || '') : '';
}
"""

_JS_COUNT_TEXT = r"""
(t) => (document.body ? document.body.innerText.split(t).length - 1 : 0)
"""

SEL_SEND_BUTTON = [
    '[class*="messageMsgInputinputAction"]',
    '[class*="MsgInputinputAction"]',
    '[class*="inputAction"]',
]

# 「续火花」表情包（表情面板里那个火焰表情）：点一下表情就直接发出，没有发送按钮
EMOJI_NAME = "续火花"

_JS_EMOJI_BTN_POS = r"""
() => {
  for (const sel of ['svg.messageMsgInputiconAction', '[class*="messageMsgInputiconAction"]']) {
    const el = document.querySelector(sel);
    if (!el) continue;
    const r = el.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  }
  return null;
}
"""

_JS_FIND_EMOJI_ITEM = r"""
(name) => {
  const items = [...document.querySelectorAll('.emojiEmojiItememojiItem, [class*="emojiItem"]')];
  for (const it of items) {
    const t = (it.innerText || '').trim();
    if (!t || !t.includes(name)) continue;
    const r = it.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  }
  return null;
}
"""

_JS_COUNT_EMOJI_MSG = r"""
() => document.querySelectorAll('[class*="MessageItemEmojiemojiBox"]').length
"""

_JS_DISMISS_MODAL = r"""
() => {
  const labels = ['取消', '保存', '稍后再说', '我知道了', '关闭'];
  for (const b of document.querySelectorAll('button,div,span')) {
    const t = (b.innerText || '').trim();
    if (labels.includes(t) && b.offsetWidth > 0 && b.offsetHeight > 0) {
      try { b.click(); return t; } catch (e) {}
    }
  }
  return '';
}
"""


def _open_conversation(page, friend_name: str) -> bool:
    """打开与某好友的会话：优先搜索 → 点「发消息」；再退回会话列表点击。"""
    try:
        page.evaluate(_JS_DISMISS_MODAL)
    except Exception:
        pass

    # 方案一：搜索框 + 「发消息」按钮（最稳，好友不在最近会话列表里也能找到）
    for _attempt in range(3):
        try:
            box = None
            for sel in SEL_SEARCH_BOX:
                cand = page.query_selector(sel)
                if cand and cand.is_visible():
                    box = cand
                    break
            if not box:
                break
            box.click(timeout=3000)
            box.fill("")
            box.type(friend_name, delay=60)
            pos = None
            for _w in range(9):
                page.wait_for_timeout(700)
                pos = page.evaluate(_JS_SEARCH_SEND_BUTTON, friend_name)
                if pos:
                    break
            if pos:
                page.mouse.click(pos["x"], pos["y"])
                for _ in range(12):
                    page.wait_for_timeout(1000)
                    if page.evaluate(_JS_HAS_MSG_INPUT):
                        logger.info("通过搜索打开会话：%s", friend_name)
                        return True
        except Exception as exc:
            logger.debug("搜索打开会话失败：%s", exc)

    # 方案二：会话列表里找（先退出搜索面板，再回到顶部逐屏下滑）
    try:
        p = page.evaluate(_JS_CANCEL_SEARCH)
        if p:
            page.mouse.click(p["x"], p["y"])
    except Exception:
        pass
    page.wait_for_timeout(1000)
    for _round in range(2):
        try:
            page.evaluate(_JS_RESET_LIST_SCROLL)
        except Exception:
            pass
        for _step in range(8):
            try:
                pos = page.evaluate(_JS_FIND_CONVERSATION, friend_name)
            except Exception:
                pos = None
            if pos:
                page.mouse.click(pos["x"], pos["y"])
                for _ in range(8):
                    page.wait_for_timeout(1000)
                    if page.evaluate(_JS_HAS_MSG_INPUT):
                        return True
            try:
                st = page.evaluate(_JS_SCROLL_CHAT) or {}
            except Exception:
                st = {}
            page.wait_for_timeout(700)
            if (not st.get("ok")) or st.get("after") == st.get("before"):
                break

    return bool(page.evaluate(_JS_HAS_MSG_INPUT))


def _click_send(page) -> bool:
    """点输入区右侧的发送图标（该操作区比图标宽，点正中会落空，要点右侧）。"""
    for btn_sel in SEL_SEND_BUTTON:
        try:
            btn = page.query_selector(btn_sel)
            if not btn or not btn.is_visible():
                continue
            box = btn.bounding_box()
            if box:
                px = box["x"] + box["width"] - 20 if box["width"] > 48 else box["x"] + box["width"] / 2
                page.mouse.click(px, box["y"] + box["height"] / 2)
                return True
        except Exception:
            continue
    return False


def _editor_clean(page) -> str:
    try:
        return (page.evaluate(_JS_EDITOR_TEXT) or "").replace("\u200b", "").strip()
    except Exception:
        return ""


def _send_once(page, friend_name: str, text: str) -> bool:
    page.goto(CHAT_URL, wait_until="domcontentloaded", timeout=60000)

    # 等聊天页基本就绪（出现搜索框即可，最多 ~12 秒）
    for _ in range(8):
        try:
            if page.query_selector(SEL_SEARCH_BOX[0]):
                break
        except Exception:
            pass
        time.sleep(1.5)

    opened = _open_conversation(page, friend_name)
    if not opened:
        logger.warning("未找到好友「%s」，跳过", friend_name)
        return False

    try:
        page.evaluate(_JS_DISMISS_MODAL)
    except Exception:
        pass

    page.wait_for_timeout(1800)
    for sel in SEL_MESSAGE_INPUT:
        try:
            inp = page.query_selector(sel)
            if not inp or not inp.is_visible():
                continue
            inp.click(timeout=3000)
            page.wait_for_timeout(300)
            inp.type(text, delay=80)
            page.wait_for_timeout(1200)
            ed_text = _editor_clean(page)
            if text.strip() and text.strip() not in ed_text:
                inp.type(text, delay=80)
                page.wait_for_timeout(600)

            before = page.evaluate(_JS_COUNT_TEXT, text)

            # 点发送图标；如果输入框仍有字（没发出去）就再点，最多 3 次。
            # 发送成功的可靠信号：输入框被清空（失败时文字会留在输入框里）。
            for _try in range(3):
                if _editor_clean(page):
                    if not _click_send(page):
                        page.keyboard.press("Enter")
                cleared = False
                for _ in range(12):  # 最多等 ~7 秒
                    page.wait_for_timeout(600)
                    if not _editor_clean(page):
                        cleared = True
                        break
                if cleared:
                    # 页面上的计数/预览可能延迟更新，稍等一下再记成功
                    for _ in range(8):
                        page.wait_for_timeout(500)
                        if page.evaluate(_JS_COUNT_TEXT, text) > before:
                            break
                    logger.info("已发送 → %s：%s", friend_name, text)
                    return True

            logger.warning("「%s」发送后输入框仍有内容，判定未发出", friend_name)
            return False
        except Exception as exc:
            logger.debug("发送尝试失败：%s", exc)
            continue
    logger.warning("「%s」输入框不可用，发送失败", friend_name)
    return False


def send_message(page, friend_name: str, text: str) -> bool:
    """给指定好友发一条消息：失败自动重试，只有聊天记录确认到才返回 True。"""
    for attempt in range(1, 4):
        if _send_once(page, friend_name, text):
            return True
        if attempt < 3:
            logger.info("「%s」第 %d 次未成功，重试…", friend_name, attempt)
            try:
                page.wait_for_timeout(1500)
            except Exception:
                pass
    logger.warning("「%s」重试后仍未发送成功", friend_name)
    return False


def _send_emoji_once(page, friend_name: str, emoji_name: str = EMOJI_NAME) -> bool:
    """打开会话 → 点表情按钮 → 点「续火花」表情。

    抖音的这个表情是「点一下就直接发出」的，不走输入框，也不用点发送按钮；
    发送成功的信号：聊天记录里多出一个表情气泡（MessageItemEmojiemojiBox）。
    """
    page.goto(CHAT_URL, wait_until="domcontentloaded", timeout=60000)

    for _ in range(8):
        try:
            if page.query_selector(SEL_SEARCH_BOX[0]):
                break
        except Exception:
            pass
        time.sleep(1.5)

    if not _open_conversation(page, friend_name):
        logger.warning("未找到好友「%s」，跳过", friend_name)
        return False

    try:
        page.evaluate(_JS_DISMISS_MODAL)
    except Exception:
        pass
    page.wait_for_timeout(1500)

    pos = page.evaluate(_JS_EMOJI_BTN_POS)
    if not pos:
        logger.warning("「%s」找不到表情按钮", friend_name)
        return False
    page.mouse.click(pos["x"], pos["y"])

    item = None
    for _ in range(15):  # 最多等 ~6 秒，等表情面板出来
        page.wait_for_timeout(400)
        try:
            item = page.evaluate(_JS_FIND_EMOJI_ITEM, emoji_name)
        except Exception:
            item = None
        if item:
            break
    if not item:
        logger.warning("「%s」表情面板里没找到「%s」表情", friend_name, emoji_name)
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        return False

    try:
        before = page.evaluate(_JS_COUNT_EMOJI_MSG) or 0
    except Exception:
        before = 0
    page.mouse.click(item["x"], item["y"])

    for _ in range(20):  # 最多等 ~8 秒，等聊天记录里出现这个表情气泡
        page.wait_for_timeout(400)
        try:
            now = page.evaluate(_JS_COUNT_EMOJI_MSG) or 0
        except Exception:
            now = 0
        if now > before:
            logger.info("已发送 → %s：[续火花表情]", friend_name)
            return True

    logger.warning("「%s」点击续火花表情后，聊天记录没有出现新表情", friend_name)
    return False


def send_emoji(page, friend_name: str, emoji_name: str = EMOJI_NAME) -> bool:
    """给指定好友发「续火花」表情包：失败自动重试。"""
    for attempt in range(1, 4):
        if _send_emoji_once(page, friend_name, emoji_name):
            return True
        if attempt < 3:
            logger.info("「%s」续火花表情第 %d 次未成功，重试…", friend_name, attempt)
            try:
                page.wait_for_timeout(1500)
            except Exception:
                pass
    logger.warning("「%s」续火花表情重试后仍未发送成功", friend_name)
    return False
