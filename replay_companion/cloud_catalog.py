"""DOM-only course & lesson catalog reader and sequential playback resolver for 智教云."""
from __future__ import annotations

from contextlib import closing
import json
import time
import threading
from functools import wraps
from typing import Any, Callable
from urllib.parse import quote, urlsplit

from .browser import CDPClient, _debug_request, portal_state
from .errors import CAMPUS_HINT
from .offline_video import tracks as read_video_tracks
from .provider import Problem
from .schedule import parse_lesson_descriptor

# A single browser profile shares one mutable catalog view across workers.
_catalog_lock = threading.RLock()


def _serialized(fn):
    @wraps(fn)
    def run(*args, **kwargs):
        cancelled = kwargs.get("cancelled")
        while not _catalog_lock.acquire(timeout=0.25):
            if cancelled and cancelled():
                raise Problem("任务已取消")
        try:
            return fn(*args, **kwargs)
        finally:
            _catalog_lock.release()
    return run


def _catalog_client(url):
    client = CDPClient(url)
    # Pagination runs as an awaited script and can outlast CDP's 5 s default.
    client.timeout = 90
    return client


def _is_player(url):
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and parsed.hostname in ("ylb.cpu.edu.cn", "skt.cpu.edu.cn")
            and "videodetail" in (parsed.path + parsed.fragment.split("?")[0]).lower())


RESOURCE_HASH = "#/teacherVideoResource.htm"
RESOURCE_URL = f"https://ylb.cpu.edu.cn/TeachingCenterStudentWeb/index.html{RESOURCE_HASH}"

_READ_CATALOG_JS = r"""(async (targetCourse) => {
  if (!['https://ylb.cpu.edu.cn', 'https://skt.cpu.edu.cn'].includes(location.origin) ||
      !/^#\/teacherVideoResource\.htm(?:\?|$)/i.test(location.hash)) return null;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const txt = (el) => String(el?.getAttribute?.('title') || el?.innerText || el?.textContent || '').replace(/\s+/g, ' ').trim();
  const isSemesterText = (s) => /^\d{4}\s*[-—–]\s*\d{4}/.test(s) || /第[一二三]学期/.test(s);
  const isPageSizeText = (s) => /^\d+\s*(?:条\/页|\/\s*page)$/i.test(s);

  const visible = el => {
    const style = getComputedStyle(el);
    return style.display !== 'none' && style.visibility !== 'hidden'
      && (!el.getClientRects || el.getClientRects().length > 0);
  };
  const busy = () => [...document.querySelectorAll('.el-loading-mask')].some(visible);
  const norm = s => String(s || '').replace(/\s+/g, ' ').trim();
  const fields = () => [...document.querySelectorAll('.el-select')]
    .filter(s => !s.closest('.el-pagination') && visible(s))
    .map(s => s.querySelector('input.el-input__inner')).filter(Boolean);
  const courseField = () => {
    const inputs = fields();
    return inputs.find(el => /课程/.test(el.placeholder))
      || inputs.find(el => !isSemesterText(norm(el.value)) && !/学期/.test(el.placeholder));
  };
  for (let i = 0; i < 60 && (!courseField() || busy()); i++) await sleep(200);
  if (!courseField() || busy()) throw new Error('目录未加载');
  const semester = fields().map(el => norm(el.value)).find(isSemesterText) || '';
  const selected = () => norm(courseField()?.value);
  let selectedCourse = selected();
  const cacheKey = Symbol.for('lectureDesk.catalog');
  const pageSignature = () => [...document.querySelectorAll('.interestItem')]
    .map(card => txt(card)).join('\n');
  const cached = globalThis[cacheKey];
  if (/*reuseCatalog*/ false && targetCourse && selectedCourse === targetCourse &&
      cached && cached.data.selectedCourse === selectedCourse && cached.data.semester === semester &&
      performance.now() - cached.time < 90000 && cached.signature && cached.signature === pageSignature()) {
    return cached.data;
  }
  delete globalThis[cacheKey];

  // Element UI retains hidden menus and may replace the input after a selection.
  const options = () => {
    for (const dd of [...document.querySelectorAll('.el-select-dropdown')].filter(visible).reverse()) {
      const items = [...dd.querySelectorAll('li.el-select-dropdown__item')]
        .filter(li => visible(li) && !li.classList.contains('is-disabled'));
      const rows = items.map(li => ({li, label: txt(li.querySelector('span') || li)}))
        .filter(({label}) => label && !isSemesterText(label) && !isPageSizeText(label));
      if (rows.length) return rows;
    }
    return [];
  };
  const closeMenu = () => {
    const input = courseField();
    if (options().length) input?.click();
    input?.blur();
  };
  let rows = options();
  if (!rows.length) courseField().click();
  let last = '';
  for (let i = 0; i < 50; i++) {
    await sleep(150);
    rows = options();
    const signature = JSON.stringify(rows.map(r => r.label));
    if (!busy() && rows.length && signature === last &&
        (!targetCourse || rows.some(r => r.label === targetCourse))) break;
    last = signature;
  }
  const courses = [...new Set(rows.map(r => r.label))];
  if (!targetCourse) {
    closeMenu();
    return {semester, selectedCourse:'', courses, lessons:[]};
  }
  const match = rows.find(r => r.label === targetCourse);
  if (!match) {
    closeMenu();
    throw new Error('所选课程已不在目录中');
  }
  const switching = targetCourse !== selectedCourse;

  const readCards = () => [...document.querySelectorAll('.interestItem')].map((card) => ({
    title: txt(card.querySelector('.videoName') || card.querySelector('.videoNameDev')),
    classes: txt(card.querySelector('.group_name_dev')),
    room: txt(card.querySelector('.room_name_dev')),
  })).filter((row) => row.title);

  const cardsSig = () => readCards().map((r) => `${r.title}|${r.room}|${r.classes}`).join('||');
  let stable = 0;
  const original = cardsSig();
  const firstCard = document.querySelector('.interestItem');
  let previous = original;
  let refreshed = !switching;
  if (switching) match.li.click();
  else closeMenu();
  for (let i = 0; i < 75; i++) {
    await sleep(200);
    selectedCourse = selected();
    const current = cardsSig();
    const ready = current || document.querySelector('.el-empty, .el-table__empty-block')
      || /暂无数据|暂无视频|暂无回放|暂无记录/.test(document.body.innerText || '');
    const loading = busy();
    refreshed ||= loading || current !== original || firstCard !== document.querySelector('.interestItem');
    stable = refreshed && selectedCourse === targetCourse && !loading && ready && current === previous ? stable + 1 : 0;
    if (stable >= (switching ? 5 : 2)) break;
    if (i === 74) throw new Error(selectedCourse === targetCourse ? '课次加载超时' : '课程切换失败');
    previous = current;
  }
  if (!cardsSig()) return {semester, selectedCourse, courses, lessons:[]};

  const activePageNum = () => {
    const active = document.querySelector('.el-pagination .el-pager li.active');
    const n = Number(txt(active));
    return Number.isFinite(n) && n > 0 ? n : 1;
  };
  const waitSettle = async (prevSig, prevPage, resizing = false) => {
    for (let i = 0; i < 48; i++) {
      await sleep(250);
      const current = cardsSig();
      if (busy() || !current) continue;
      if (resizing ? (current !== prevSig || i >= 4) : (current !== prevSig && activePageNum() !== prevPage)) {
        await sleep(160);
        if (!busy() && cardsSig() === current) return;
      }
    }
    throw new Error("分页加载超时");
  };

  // Try expanding page size selector (.el-pagination__sizes) if available
  const sizeInput = document.querySelector('.el-pagination .el-pagination__sizes .el-select input.el-input__inner');
  if (sizeInput && visible(sizeInput) && document.querySelector('.el-pagination .el-pager li.number')) {
    const curSizeMatch = String(sizeInput.value || '').match(/(\d+)/);
    const curSize = curSizeMatch ? Number(curSizeMatch[1]) : 10;
    sizeInput.click();
    await sleep(220);
    const sizeDropdowns = [...document.querySelectorAll('.el-select-dropdown__list')].filter(visible).reverse();
    let bestItem = null;
    let bestSize = curSize;
    for (const ul of sizeDropdowns) {
      const items = [...ul.querySelectorAll('li.el-select-dropdown__item')];
      const sizeItems = items.filter((li) => isPageSizeText(txt(li.querySelector('span') || li)));
      if (!sizeItems.length) continue;
      for (const li of sizeItems) {
        const m = txt(li.querySelector('span') || li).match(/(\d+)/);
        const n = m ? Number(m[1]) : 0;
        if (n > bestSize) {
          bestSize = n;
          bestItem = li;
        }
      }
      break;
    }
    if (bestItem) {
      const prevSig = cardsSig();
      const prevPage = activePageNum();
      bestItem.click();
      await waitSettle(prevSig, prevPage, true);
    } else {
      if (sizeDropdowns.some(ul => isPageSizeText(txt(ul.querySelector("li"))))) sizeInput.click();
      sizeInput.blur();
    }
  }

  const findPagerItem = (pageNum) => [...document.querySelectorAll('.el-pagination .el-pager li.number')]
    .find((li) => Number(txt(li)) === pageNum);
  const getNextControl = () => {
    const nextBtn = document.querySelector('.el-pagination button.btn-next');
    if (nextBtn && !nextBtn.disabled && !nextBtn.classList.contains('disabled') && nextBtn.getAttribute('aria-disabled') !== 'true') {
      return nextBtn;
    }
    const nextPager = findPagerItem(activePageNum() + 1);
    if (nextPager && !nextPager.classList.contains('disabled')) return nextPager;
    return null;
  };

  // Reset to page 1 before collecting across all pages
  const initialPage = activePageNum();
  if (initialPage > 1) {
    const p1 = findPagerItem(1);
    if (p1) {
      const prevSig = cardsSig();
      p1.click();
      await waitSettle(prevSig, initialPage);
    }
  }

  const lessons = [];
  const seenLessons = new Map();
  const collectCurrent = () => {
    for (const row of readCards()) {
      const key = `${row.title}\u0000${row.room}\u0000${row.classes}`;
      if (seenLessons.has(key)) {
        seenLessons.get(key).ambiguous = true;
        continue;
      }
      const item = { index: lessons.length, ...row };
      seenLessons.set(key, item);
      lessons.push(item);
    }
  };
  collectCurrent();

  for (let step = 0; step < 50; step++) {
    const nextCtrl = getNextControl();
    if (!nextCtrl) break;
    const prevSig = cardsSig();
    const prevPage = activePageNum();
    nextCtrl.click();
    await waitSettle(prevSig, prevPage);
    if (cardsSig() === prevSig && activePageNum() === prevPage) throw new Error('未能翻页');
    collectCurrent();
  }

  if (getNextControl()) throw new Error('目录页数过多，请按课程筛选');
  // Return to page 1 cleanly if pagination moved forward
  if (activePageNum() > 1) {
    const p1 = findPagerItem(1);
    if (p1) {
      const prevSig = cardsSig();
      const prevPage = activePageNum();
      p1.click();
      await waitSettle(prevSig, prevPage);
    } else {
      for (let back = 0; back < 50 && activePageNum() > 1; back++) {
        const prevBtn = document.querySelector('.el-pagination button.btn-prev');
        if (!prevBtn || prevBtn.disabled || prevBtn.classList.contains('disabled')) break;
        const prevSig = cardsSig();
        const prevPage = activePageNum();
        prevBtn.click();
        await waitSettle(prevSig, prevPage);
      }
    }
  }

  if (selected() !== targetCourse) throw new Error("课程切换失败");
  const data = {
    semester,
    selectedCourse,
    courses,
    lessons,
  };
  globalThis[cacheKey] = {data, signature: pageSignature(), time: performance.now()};
  return data;
})(__TARGET_COURSE__)"""

_CLICK_LESSON_JS = r"""(async (targetTitle, targetRoom, targetClasses, activate) => {
  if (!['https://ylb.cpu.edu.cn', 'https://skt.cpu.edu.cn'].includes(location.origin) ||
      !/^#\/teacherVideoResource\.htm(?:\?|$)/i.test(location.hash)) return false;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const txt = (el) => String(el?.getAttribute?.('title') || el?.innerText || el?.textContent || '').replace(/\s+/g, ' ').trim();
  const norm = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const findAndClick = () => {
    const cards = [...document.querySelectorAll('.interestItem')];
    const matches = cards.filter((card) => {
      const title = txt(card.querySelector('.videoName') || card.querySelector('.videoNameDev'));
      return title === norm(targetTitle)
        && (!targetRoom || txt(card.querySelector('.room_name_dev')) === norm(targetRoom))
        && (!targetClasses || txt(card.querySelector('.group_name_dev')) === norm(targetClasses));
    });
    if (matches.length > 1) throw new Error('课次重复，请单独打开播放页');
    if (!matches.length) return false;
    if (!activate) return true;
    const chosen = matches[0];
    // A comma selector can return an avatar before the lesson title in DOM order.
    const target = chosen.querySelector('.el-icon-video-play, .playIcon, .playBtn, [title="播放"]')
      || chosen.querySelector('.videoName') || chosen.querySelector('.videoNameDev');
    if (!target) return false;
    target.click();
    return true;
  };
  if (findAndClick()) return true;
  if (activate) return false;

  const cardsSig = () => [...document.querySelectorAll('.interestItem')]
    .map((c) => `${txt(c.querySelector('.videoName') || c.querySelector('.videoNameDev'))}|${txt(c.querySelector('.room_name_dev'))}`)
    .join('||');
  const activePageNum = () => {
    const active = document.querySelector('.el-pagination .el-pager li.active');
    const n = Number(txt(active));
    return Number.isFinite(n) && n > 0 ? n : 1;
  };
  const findPagerItem = (pageNum) => [...document.querySelectorAll('.el-pagination .el-pager li.number')]
    .find((li) => Number(txt(li)) === pageNum);
  const waitSettle = async (prevSig, prevPage) => {
    for (let i = 0; i < 16; i++) {
      await sleep(250);
      const loading = document.querySelector('.el-loading-mask');
      const loadingVisible = loading && getComputedStyle(loading).display !== 'none';
      if (!loadingVisible && cardsSig() !== prevSig && cardsSig()) {
        await sleep(160);
        return;
      }
    }
    if (activePageNum() !== prevPage || cardsSig() !== prevSig || !cardsSig()) throw new Error("分页加载超时");
  };
  const getNextControl = () => {
    const nextBtn = document.querySelector('.el-pagination button.btn-next');
    if (nextBtn && !nextBtn.disabled && !nextBtn.classList.contains('disabled') && nextBtn.getAttribute('aria-disabled') !== 'true') {
      return nextBtn;
    }
    const nextPager = findPagerItem(activePageNum() + 1);
    if (nextPager && !nextPager.classList.contains('disabled')) return nextPager;
    return null;
  };

  if (activePageNum() > 1) {
    const p1 = findPagerItem(1);
    if (p1) {
      const prevSig = cardsSig();
      const prevPage = activePageNum();
      p1.click();
      await waitSettle(prevSig, prevPage);
      if (findAndClick()) return true;
    }
  }

  for (let step = 0; step < 50; step++) {
    const nextCtrl = getNextControl();
    if (!nextCtrl) break;
    const prevSig = cardsSig();
    const prevPage = activePageNum();
    nextCtrl.click();
    await waitSettle(prevSig, prevPage);
    if (findAndClick()) return true;
    if (cardsSig() === prevSig && activePageNum() === prevPage) throw new Error('未能翻页');
  }
  return false;
})(__TARGET_TITLE__, __TARGET_ROOM__, __TARGET_CLASSES__, __ACTIVATE__)"""


def _snapshot_pages(browser: Any) -> list[dict[str, Any]]:
    with browser.lock:
        if not browser._alive():
            raise Problem("请点击「登录并同步课程」，在学校窗口完成统一认证")
        return browser._pages()


def _find_tab_ws(browser: Any, tab_id: str) -> str:
    pages = _snapshot_pages(browser)
    for item in pages:
        if item.get("id") == tab_id and _is_player(item.get("url", "")) and item.get("webSocketDebuggerUrl"):
            return str(item["webSocketDebuggerUrl"])
    raise Problem("云课堂标签页已关闭，请重新选择或打开")


def _default_close_tab(browser: Any, tab_id: str) -> None:
    if not browser.port:
        return
    try:
        _debug_request(browser.port, "/json/close/" + quote(tab_id, safe=""))
    except OSError:
        pass


def ensure_resource_tab(
    browser: Any,
    tab_id: str | None = None,
    *,
    client_factory: Callable[[str], Any] | None = None,
) -> tuple[str, str]:
    """Locate an open #/teacherVideoResource.htm tab or navigate a logged-in portal tab to it."""
    factory = client_factory or _catalog_client
    pages = _snapshot_pages(browser)
    prepare = getattr(browser, "prepare_school_page", None)
    for item in sorted(pages, key=lambda p: p.get("id") != tab_id):
        if portal_state(item.get("url", "")) == "library" and item.get("webSocketDebuggerUrl"):
            if prepare:
                prepare(item["webSocketDebuggerUrl"])
            return str(item["id"]), str(item["webSocketDebuggerUrl"])
    for item in pages:
        url = str(item.get("url") or "")
        host = (urlsplit(url).hostname or "").lower()
        if host == "ylb.cpu.edu.cn" and portal_state(url) == "home" and item.get("webSocketDebuggerUrl"):
            ws = str(item["webSocketDebuggerUrl"])
            if prepare:
                prepare(ws)
            with closing(factory(ws)) as client:
                result = client.call("Page.navigate", {"url": RESOURCE_URL})
                if result.get("errorText"):
                    raise Problem("课堂实录连接失败，请检查校园网或学校 VPN 后重新同步")
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline:
                    time.sleep(0.25)
                    res = client.call(
                        "Runtime.evaluate",
                        {
                            "expression": ("location.origin === 'https://ylb.cpu.edu.cn' && "
                                           "location.hash.includes('teacherVideoResource') && "
                                           "Boolean(document.querySelector('.el-select, .interestItem, .el-empty'))"),
                            "returnByValue": True,
                        },
                    )
                    if res.get("result", {}).get("value") is True:
                        return str(item["id"]), ws
            raise Problem("未能进入「课堂实录」列表页，请在专用浏览器中手动点击左侧「课堂实录」后重试")
    raise Problem("请点击「登录并同步课程」，等待学校完成统一认证后重试")


@_serialized
def read_cloud_catalog(
    browser: Any,
    tab_id: str | None = None,
    course_name: str | None = None,
    *,
    reuse_catalog: bool = False,
    client_factory: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Read visible semester, course dropdown options, and all paginated lesson cards from #/teacherVideoResource.htm."""
    factory = client_factory or _catalog_client
    resolved_tab_id, ws_url = ensure_resource_tab(browser, tab_id, client_factory=factory)
    expr = _READ_CATALOG_JS.replace("__TARGET_COURSE__", json.dumps(str(course_name or "").strip()))
    if reuse_catalog:
        expr = expr.replace("/*reuseCatalog*/ false", "true", 1)
    try:
        with closing(factory(ws_url)) as client:
            res = client.call(
                "Runtime.evaluate",
                {"expression": expr, "awaitPromise": True, "returnByValue": True},
            )
    except Problem:
        raise
    except TimeoutError as exc:
        raise Problem("读取目录超时，请先在课堂实录筛选单门课程") from exc
    except Exception as exc:
        raise Problem("读取云课堂课程目录失败，请确认专用浏览器中「课堂实录」已加载完成") from exc

    if res.get("exceptionDetails"):
        details = res["exceptionDetails"]
        reason = str((details.get("exception") or {}).get("description", "")).splitlines()
        messages = {
            "目录未加载": "学校课程菜单还未加载，请稍后刷新课程目录",
            "所选课程已不在目录中": "学校菜单中未找到这门课，请确认学期后刷新课程目录",
            "课程切换失败": "学校页面未切换到所选课程，请重新选择",
            "课次加载超时": "课次仍在加载，请稍后重新选择这门课",
            "分页加载超时": "课次翻页超时，请稍后重新选择这门课",
            "未能翻页": "学校页面未完成翻页，请重新选择这门课",
            "目录页数过多，请按课程筛选": "课次页数过多，请在学校窗口缩小范围",
        }
        key = reason[0].removeprefix("Error: ") if reason else ""
        raise Problem(messages.get(key, "读取课堂实录失败，请确认学校页面已加载后重试"))
    payload = res.get("result", {}).get("value")
    if not isinstance(payload, dict):
        raise Problem("未读取到「课堂实录」课程目录，请确认页面已登录并加载完成")

    lessons: list[dict[str, Any]] = []
    for item in payload.get("lessons") or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        parsed = parse_lesson_descriptor(title)
        lessons.append({
            "index": len(lessons),
            "title": title,
            "room": str(item.get("room") or "").strip(),
            "classes": str(item.get("classes") or "").strip(),
            "ambiguous": bool(item.get("ambiguous")),
            "week": parsed["week"],
            "weekMeta": parsed["weekMeta"],
            "date": parsed["date"],
            "weekday": parsed["weekday"],
            "weekdayLabel": parsed["weekdayLabel"],
            "section": parsed["section"],
        })

    return {
        "tabId": resolved_tab_id,
        "semester": str(payload.get("semester") or "").strip(),
        "selectedCourse": str(payload.get("selectedCourse") or "").strip(),
        "courses": [str(c).strip() for c in (payload.get("courses") or []) if str(c).strip()],
        "lessons": lessons,
    }


@_serialized
def resolve_lesson_tracks(
    browser: Any,
    tab_id: str | None,
    course_name: str,
    lesson_title: str,
    lesson_room: str = "",
    *,
    classes: str = "",
    semester: str = "",
    cancelled: Callable[[], bool] | None = None,
    client_factory: Callable[[str], Any] | None = None,
    tracks_fn: Callable[[Any, str], list[Any]] | None = None,
    close_tab_fn: Callable[[Any, str], None] | None = None,
) -> tuple[str, list[Any]]:
    """Open one selected lesson card in the browser, extract authorized <video> tracks, and restore."""
    factory = client_factory or _catalog_client
    is_cancelled = cancelled or (lambda: False)
    reader = tracks_fn or read_video_tracks
    closer = close_tab_fn or _default_close_tab
    if is_cancelled():
        raise Problem("任务已取消")

    list_tab_id, list_ws = ensure_resource_tab(browser, tab_id, client_factory=factory)
    original_url = next((item["url"] for item in _snapshot_pages(browser)
                         if item.get("id") == list_tab_id and portal_state(item.get("url", "")) == "library"), "")
    if not original_url:
        raise Problem("课堂实录目录已关闭或正在跳转，请重新选择")
    if course_name:
        catalog = read_cloud_catalog(browser, list_tab_id, course_name=course_name,
                                     reuse_catalog=True, client_factory=factory)
        if catalog["selectedCourse"] != course_name or (semester and catalog["semester"] != semester):
            raise Problem("学期或课程已变化，请重新同步课堂实录")
        matches = [row for row in catalog["lessons"] if row["title"] == lesson_title
                   and (not lesson_room or row["room"] == lesson_room)
                   and (not classes or row["classes"] == classes)]
        if len(matches) != 1 or matches[0]["ambiguous"]:
            raise Problem(f"无法唯一定位课次「{lesson_title}」，请刷新目录或单独打开播放页")
        classes = matches[0]["classes"]
        lesson_room = matches[0]["room"]
    if is_cancelled():
        raise Problem("任务已取消")

    click_expr = (
        _CLICK_LESSON_JS
        .replace("__TARGET_TITLE__", json.dumps(str(lesson_title or "").strip()))
        .replace("__TARGET_ROOM__", json.dumps(str(lesson_room or "").strip()))
        .replace("__TARGET_CLASSES__", json.dumps(classes))
    )
    with closing(factory(list_ws)) as client:
        # Pagination can take several seconds. Only the final synchronous click
        # should have the browser activation needed to open a playback tab.
        for activate in (False, True):
            if is_cancelled():
                raise Problem("任务已取消")
            if activate:
                before = {p["id"]: p.get("url", "") for p in _snapshot_pages(browser)}
                if before.get(list_tab_id) != original_url:
                    raise Problem("课堂实录页面已变化，请刷新目录后重试")
            result = client.call("Runtime.evaluate", {
                "expression": click_expr.replace("__ACTIVATE__", json.dumps(activate)),
                "awaitPromise": True, "returnByValue": True, "userGesture": activate,
            })
            if result.get("exceptionDetails"):
                raise Problem("目录翻页失败或存在重复课次，请单独打开播放页")
            if result.get("result", {}).get("value") is not True:
                raise Problem(f"未在当前「{course_name or '课堂实录'}」列表找到课次：{lesson_title}")

    play_tab_id = ""
    opened_new_tab = False
    deadline = time.monotonic() + 25.0
    while time.monotonic() < deadline:
        pages = _snapshot_pages(browser)
        changed = [p for p in pages if p["id"] not in before or p.get("url") != before[p["id"]]]
        players = [p for p in changed if _is_player(p.get("url", ""))]
        if len(players) > 1:
            raise Problem("同时打开了多个播放页，请单独打开目标课次后检测")
        if players:
            play_tab_id = players[0]["id"]
            opened_new_tab = play_tab_id not in before
            break
        if any(p.get("campusError") for p in changed):
            raise Problem(CAMPUS_HINT + "学校播放页连接失败，请恢复连接后重试")
        if any(portal_state(p.get("url", "")) in ("login", "mistake") for p in changed):
            for page in changed:
                if portal_state(page.get("url", "")) == "login" and hasattr(browser, "prepare_school_page"):
                    browser.prepare_school_page(page["webSocketDebuggerUrl"])
                    break
            raise Problem("学校登录已失效，请重新登录并同步课程")
        if is_cancelled():
            raise Problem("任务已取消")
        time.sleep(0.25)

    if not play_tab_id:
        raise Problem(f"未检测到「{lesson_title}」的播放页，请在学校窗口检查弹窗或手动打开该课次，再点「检测单节 MP4」")

    found_tracks: list[Any] = []
    try:
        if hasattr(browser, "prepare_school_page"):
            browser.prepare_school_page(_find_tab_ws(browser, play_tab_id))
        track_deadline = time.monotonic() + 20.0
        while time.monotonic() < track_deadline:
            if is_cancelled():
                raise Problem("任务已取消")
            try:
                found_tracks = reader(browser, play_tab_id)
            except Problem:
                found_tracks = []
            if found_tracks:
                break
            time.sleep(0.35)
        if not found_tracks:
            raise Problem(
                CAMPUS_HINT
                + f"「{lesson_title}」播放页未检测到已验证的授权 MP4 媒体流（可能是播放器加载慢或受保护流），请在学校窗口确认能否正常播放"
            )
        return play_tab_id, found_tracks
    finally:
        if opened_new_tab and play_tab_id:
            closer(browser, play_tab_id)
        elif play_tab_id == list_tab_id:
            try:
                ws = _find_tab_ws(browser, list_tab_id)
                with closing(factory(ws)) as client:
                    client.call("Page.navigate", {"url": original_url})
                # Do not release the shared catalog to the next worker mid-navigation.
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    if any(page.get("id") == list_tab_id and portal_state(page.get("url", "")) == "library"
                           for page in _snapshot_pages(browser)):
                        break
                    time.sleep(0.2)
            except Exception:
                pass
