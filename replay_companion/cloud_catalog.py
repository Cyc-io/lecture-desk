"""DOM-only course & lesson catalog reader and sequential playback resolver for 智教云."""
from __future__ import annotations

from contextlib import closing
import json
import time
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx

from .browser import CDPClient, portal_state
from .errors import CAMPUS_HINT
from .offline_video import tracks as read_video_tracks
from .provider import Problem
from .schedule import parse_lesson_descriptor

RESOURCE_HASH = "#/teacherVideoResource.htm"
RESOURCE_URL = f"https://ylb.cpu.edu.cn/TeachingCenterStudentWeb/index.html{RESOURCE_HASH}"

_READ_CATALOG_JS = r"""(async (targetCourse) => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const txt = (el) => String(el?.getAttribute?.('title') || el?.innerText || el?.textContent || '').replace(/\s+/g, ' ').trim();
  const isSemesterText = (s) => /^\d{4}\s*[-—–]\s*\d{4}/.test(s) || /第[一二三]学期/.test(s);
  const isPageSizeText = (s) => /^\d+\s*(?:条\/页|\/\s*page)$/i.test(s);

  const selects = [...document.querySelectorAll('.el-select')].filter((s) => !s.closest('.el-pagination'));
  const inputs = selects.map((s) => s.querySelector('input.el-input__inner')).filter(Boolean);
  let semester = '';
  let courseInput = null;
  for (const inp of inputs) {
    const val = String(inp.value || '').trim();
    if (!semester && isSemesterText(val)) {
      semester = val;
    } else if (!courseInput) {
      courseInput = inp;
    }
  }
  if (!courseInput && inputs.length >= 2) courseInput = inputs[1];
  if (!courseInput && inputs.length === 1) courseInput = inputs[0];

  const getDropdownItems = () => {
    const dropdowns = [...document.querySelectorAll('.el-select-dropdown')];
    const visibleLists = dropdowns
      .filter((dd) => {
        try {
          const st = getComputedStyle(dd);
          return st.display !== 'none' && st.visibility !== 'hidden';
        } catch {
          return true;
        }
      })
      .map((dd) => dd.querySelector('.el-select-dropdown__list'))
      .filter(Boolean);
    const lists = visibleLists.length ? visibleLists : [...document.querySelectorAll('.el-select-dropdown__list')];
    for (const ul of lists.reverse()) {
      const items = [...ul.querySelectorAll('li.el-select-dropdown__item')];
      const labels = items.map((li) => txt(li.querySelector('span') || li)).filter(Boolean);
      if (labels.length && !labels.every(isSemesterText) && !labels.every(isPageSizeText)) {
        return items;
      }
    }
    return [];
  };

  let courseItems = getDropdownItems();
  if (!courseItems.length && courseInput) {
    courseInput.click();
    await sleep(220);
    courseItems = getDropdownItems();
  }
  const courses = [];
  const seen = new Set();
  for (const li of courseItems) {
    const label = txt(li.querySelector('span') || li);
    if (label && !isSemesterText(label) && !isPageSizeText(label) && !seen.has(label)) {
      seen.add(label);
      courses.push(label);
    }
  }

  let selectedCourse = String(courseInput?.value || '').trim();
  if (targetCourse && targetCourse !== selectedCourse) {
    const match = courseItems.find((li) => txt(li.querySelector('span') || li) === targetCourse);
    if (match) {
      const prevFirst = txt(document.querySelector('.interestItem .videoName'));
      match.click();
      selectedCourse = targetCourse;
      for (let i = 0; i < 16; i++) {
        await sleep(250);
        const loading = document.querySelector('.el-loading-mask');
        const loadingVisible = loading && getComputedStyle(loading).display !== 'none';
        const curFirst = txt(document.querySelector('.interestItem .videoName'));
        if (!loadingVisible && (curFirst !== prevFirst || i >= 4)) break;
      }
      await sleep(180);
    }
  } else if (courseInput) {
    try { courseInput.blur(); } catch {}
    document.body.click();
  }

  const readCards = () => [...document.querySelectorAll('.interestItem')].map((card) => ({
    title: txt(card.querySelector('.videoName') || card.querySelector('.videoNameDev')),
    classes: txt(card.querySelector('.group_name_dev')),
    room: txt(card.querySelector('.room_name_dev')),
  })).filter((row) => row.title);

  const cardsSig = () => readCards().map((r) => `${r.title}|${r.room}|${r.classes}`).join('||');
  const activePageNum = () => {
    const active = document.querySelector('.el-pagination .el-pager li.active');
    const n = Number(txt(active));
    return Number.isFinite(n) && n > 0 ? n : 1;
  };
  const waitSettle = async (prevSig, prevPage) => {
    for (let i = 0; i < 16; i++) {
      await sleep(250);
      const loading = document.querySelector('.el-loading-mask');
      const loadingVisible = loading && getComputedStyle(loading).display !== 'none';
      const changed = cardsSig() !== prevSig || activePageNum() !== prevPage;
      if (!loadingVisible && (changed || i >= 4)) break;
    }
    await sleep(160);
  };

  // Try expanding page size selector (.el-pagination__sizes) if available
  const sizeInput = document.querySelector('.el-pagination .el-pagination__sizes .el-select input.el-input__inner');
  if (sizeInput) {
    const curSizeMatch = String(sizeInput.value || '').match(/(\d+)/);
    const curSize = curSizeMatch ? Number(curSizeMatch[1]) : 10;
    sizeInput.click();
    await sleep(220);
    const sizeDropdowns = [...document.querySelectorAll('.el-select-dropdown__list')].reverse();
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
      await waitSettle(prevSig, prevPage);
    } else {
      try { sizeInput.blur(); } catch {}
      document.body.click();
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
  const seenLessons = new Set();
  const collectCurrent = () => {
    for (const row of readCards()) {
      const key = `${row.title}\u0000${row.room}\u0000${row.classes}`;
      if (seenLessons.has(key)) continue;
      seenLessons.add(key);
      lessons.push({ index: lessons.length, ...row });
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
    if (cardsSig() === prevSig && activePageNum() === prevPage) break;
    collectCurrent();
  }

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

  return {
    hash: String(location.hash || ''),
    semester,
    selectedCourse: selectedCourse || String(courseInput?.value || '').trim(),
    courses,
    lessons,
  };
})(__TARGET_COURSE__)"""

_CLICK_LESSON_JS = r"""(async (targetTitle, targetRoom) => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const txt = (el) => String(el?.getAttribute?.('title') || el?.innerText || el?.textContent || '').replace(/\s+/g, ' ').trim();
  const norm = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const findAndClick = () => {
    const cards = [...document.querySelectorAll('.interestItem')];
    let chosen = cards.find((card) => {
      const title = norm(txt(card.querySelector('.videoName') || card.querySelector('.videoNameDev')));
      const room = norm(txt(card.querySelector('.room_name_dev')));
      return title === norm(targetTitle) && (!targetRoom || room === norm(targetRoom));
    });
    if (!chosen) {
      chosen = cards.find((card) => norm(txt(card.querySelector('.videoName') || card.querySelector('.videoNameDev'))) === norm(targetTitle));
    }
    if (!chosen) return false;
    const target = chosen.querySelector('.videoNameDev, .videoName, .userIcon') || chosen;
    target.click();
    return true;
  };
  if (findAndClick()) return true;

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
      const changed = cardsSig() !== prevSig || activePageNum() !== prevPage;
      if (!loadingVisible && (changed || i >= 4)) break;
    }
    await sleep(160);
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
    if (cardsSig() === prevSig && activePageNum() === prevPage) break;
  }
  return false;
})(__TARGET_TITLE__, __TARGET_ROOM__)"""


def _snapshot_pages(browser: Any) -> list[dict[str, Any]]:
    with browser.lock:
        if not browser._alive():
            raise Problem("请先点击「打开云课堂」并在专用浏览器中完成登录")
        return browser._pages()


def _find_tab_ws(browser: Any, tab_id: str) -> str:
    pages = _snapshot_pages(browser)
    for item in pages:
        if item.get("id") == tab_id and item.get("webSocketDebuggerUrl"):
            return str(item["webSocketDebuggerUrl"])
    raise Problem("云课堂标签页已关闭，请重新选择或打开")


def _default_close_tab(browser: Any, tab_id: str) -> None:
    if not browser.port:
        return
    try:
        httpx.get(f"http://127.0.0.1:{browser.port}/json/close/{tab_id}", timeout=3, trust_env=False)
    except httpx.HTTPError:
        pass


def ensure_resource_tab(
    browser: Any,
    tab_id: str | None = None,
    *,
    client_factory: Callable[[str], Any] | None = None,
) -> tuple[str, str]:
    """Locate an open #/teacherVideoResource.htm tab or navigate a logged-in portal tab to it."""
    factory = client_factory or CDPClient
    pages = _snapshot_pages(browser)
    if tab_id:
        for item in pages:
            if item.get("id") == tab_id and portal_state(item.get("url", "")) == "library" and item.get("webSocketDebuggerUrl"):
                return str(item["id"]), str(item["webSocketDebuggerUrl"])
    for item in pages:
        if portal_state(item.get("url", "")) == "library" and item.get("webSocketDebuggerUrl"):
            return str(item["id"]), str(item["webSocketDebuggerUrl"])
    for item in pages:
        url = str(item.get("url") or "")
        host = (urlsplit(url).hostname or "").lower()
        if host == "ylb.cpu.edu.cn" and portal_state(url) != "loading" and item.get("webSocketDebuggerUrl"):
            ws = str(item["webSocketDebuggerUrl"])
            with closing(factory(ws)) as client:
                client.call("Page.navigate", {"url": RESOURCE_URL})
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    time.sleep(0.25)
                    res = client.call(
                        "Runtime.evaluate",
                        {
                            "expression": "location.hash.includes('teacherVideoResource') && Boolean(document.querySelector('.el-select, .interestItem'))",
                            "returnByValue": True,
                        },
                    )
                    if res.get("result", {}).get("value") is True:
                        return str(item["id"]), ws
            raise Problem("未能进入「课堂实录」列表页，请在专用浏览器中手动点击左侧「课堂实录」后重试")
    raise Problem("请先点击「打开云课堂」完成校园网登录并进入「课堂实录」页面")


def read_cloud_catalog(
    browser: Any,
    tab_id: str | None = None,
    course_name: str | None = None,
    *,
    client_factory: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Read visible semester, course dropdown options, and all paginated lesson cards from #/teacherVideoResource.htm."""
    factory = client_factory or CDPClient
    resolved_tab_id, ws_url = ensure_resource_tab(browser, tab_id, client_factory=factory)
    expr = _READ_CATALOG_JS.replace("__TARGET_COURSE__", json.dumps(str(course_name or "").strip()))
    try:
        with closing(factory(ws_url)) as client:
            res = client.call(
                "Runtime.evaluate",
                {"expression": expr, "awaitPromise": True, "returnByValue": True},
            )
    except Problem:
        raise
    except Exception as exc:
        raise Problem("读取云课堂课程目录失败，请确认专用浏览器中「课堂实录」已加载完成") from exc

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


def resolve_lesson_tracks(
    browser: Any,
    tab_id: str | None,
    course_name: str,
    lesson_title: str,
    lesson_room: str = "",
    *,
    cancelled: Callable[[], bool] | None = None,
    client_factory: Callable[[str], Any] | None = None,
    tracks_fn: Callable[[Any, str], list[Any]] | None = None,
    close_tab_fn: Callable[[Any, str], None] | None = None,
) -> tuple[str, list[Any]]:
    """Open one selected lesson card in the browser, extract authorized <video> tracks, and restore."""
    factory = client_factory or CDPClient
    is_cancelled = cancelled or (lambda: False)
    reader = tracks_fn or read_video_tracks
    closer = close_tab_fn or _default_close_tab
    if is_cancelled():
        raise Problem("任务已取消")

    list_tab_id, list_ws = ensure_resource_tab(browser, tab_id, client_factory=factory)
    if course_name:
        read_cloud_catalog(browser, list_tab_id, course_name=course_name, client_factory=factory)

    before_ids = {str(p.get("id") or "") for p in _snapshot_pages(browser)}
    click_expr = (
        _CLICK_LESSON_JS
        .replace("__TARGET_TITLE__", json.dumps(str(lesson_title or "").strip()))
        .replace("__TARGET_ROOM__", json.dumps(str(lesson_room or "").strip()))
    )
    with closing(factory(list_ws)) as client:
        clicked = client.call(
            "Runtime.evaluate",
            {"expression": click_expr, "awaitPromise": True, "returnByValue": True},
        )
        if clicked.get("result", {}).get("value") is not True:
            raise Problem(f"未在当前「{course_name or '课堂实录'}」列表找到课次：{lesson_title}")

    play_tab_id = ""
    opened_new_tab = False
    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        if is_cancelled():
            raise Problem("任务已取消")
        pages = _snapshot_pages(browser)
        for item in pages:
            pid = str(item.get("id") or "")
            url = str(item.get("url") or "")
            if pid and pid not in before_ids and "videoDetail" in url:
                play_tab_id = pid
                opened_new_tab = True
                break
        if play_tab_id:
            break
        for item in pages:
            pid = str(item.get("id") or "")
            url = str(item.get("url") or "")
            if pid == list_tab_id and "videoDetail" in url:
                play_tab_id = list_tab_id
                break
        if play_tab_id:
            break
        time.sleep(0.25)

    if not play_tab_id:
        raise Problem(CAMPUS_HINT + f"打开「{lesson_title}」播放页超时，请确认专用浏览器未关闭且已登录")

    found_tracks: list[Any] = []
    try:
        track_deadline = time.monotonic() + 10.0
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
                + f"「{lesson_title}」播放页未检测到已验证的授权 MP4 媒体流（可能是播放器加载慢或受保护流），可单独打开后用「实时录制」"
            )
        return play_tab_id, found_tracks
    finally:
        if opened_new_tab and play_tab_id:
            closer(browser, play_tab_id)
        elif play_tab_id == list_tab_id:
            try:
                ws = _find_tab_ws(browser, list_tab_id)
                with closing(factory(ws)) as client:
                    client.call("Page.navigate", {"url": RESOURCE_URL})
            except Exception:
                pass
