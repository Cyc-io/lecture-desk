"""Tests for weekly timetable matching, DOM cloud catalog pagination, and cloud_lesson pipeline."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import httpx

from replay_companion.__main__ import make_server
from replay_companion.benchmarks import SpeedHistory
from replay_companion.cloud_catalog import (
    _CLICK_LESSON_JS,
    _READ_CATALOG_JS,
    read_cloud_catalog,
    resolve_lesson_tracks,
)
from replay_companion.engine import Engine, read
from replay_companion.media_registry import MediaRegistry
from replay_companion.offline_pipeline import build_resource_policies, run_offline_pipeline
from replay_companion.offline_video import Track
from replay_companion.provider import DEFAULTS, Problem, configure
from replay_companion.schedule import match_schedule_entry, normalize_weekly_schedule, parse_lesson_descriptor
from replay_companion.stage_cache import FingerprintIndex
from tests.test_offline_pipeline import make_synthetic_mp4


class _FakeBrowser:
    def __init__(self, pages):
        self.lock = threading.Lock()
        self.port = 9222
        self._pages_list = list(pages)
        self.closed_tabs = []

    def _alive(self):
        return True

    def _pages(self):
        return [dict(p) for p in self._pages_list]

    def tabs(self):
        return {"tabs": self._pages()}


class ScheduleAndCatalogTests(unittest.TestCase):
    def test_parse_lesson_descriptor_and_weekly_matching(self):
        parsed = parse_lesson_descriptor("【第14周】 2026-12-02 星期三 第6节次")
        self.assertEqual(parsed["week"], "第14周")
        self.assertEqual(parsed["date"], "2026-12-02")
        self.assertEqual(parsed["weekday"], 3)
        self.assertEqual(parsed["weekdayLabel"], "星期三")
        self.assertEqual(parsed["section"], "第6节次")

        rules = normalize_weekly_schedule([
            {"weekday": 3, "section": "第5-6节", "startTime": "14:00", "endTime": "15:40", "course": "药理学", "templateId": "pharmacy"},
            {"weekday": 1, "section": "第1-2节", "startTime": "08:00", "endTime": "09:40", "course": "高等数学（一）", "templateId": "math"},
        ])
        self.assertEqual(len(rules), 2)

        hit_card = match_schedule_entry(rules, text="【第14周】 2026-12-02 星期三 第6节次")
        self.assertTrue(hit_card["matched"])
        self.assertEqual(hit_card["course"], "药理学")
        self.assertEqual(hit_card["templateId"], "pharmacy")
        self.assertEqual(hit_card["section"], "第6节次")

        hit_file = match_schedule_entry(rules, text="D:\\录播\\2026-12-02_13-50-00_merged.mp4")
        self.assertTrue(hit_file["matched"])
        self.assertEqual(hit_file["course"], "药理学")
        self.assertEqual(hit_file["time"], "13:50")

        miss = match_schedule_entry(rules, text="2026-12-03_10-00-00.mp4")
        self.assertFalse(miss["matched"])
        self.assertEqual(miss["course"], "")

        with self.assertRaises(ValueError):
            normalize_weekly_schedule([{"weekday": 9, "course": "坏数据", "section": "1"}])
        with self.assertRaises(ValueError):
            normalize_weekly_schedule([{"weekday": 1, "course": "坏时间", "startTime": "10:00", "endTime": "09:00"}])

        cfg = configure(DEFAULTS, {**DEFAULTS, "weeklySchedule": rules})
        self.assertEqual(len(cfg["weeklySchedule"]), 2)
        with self.assertRaises(Problem):
            configure(DEFAULTS, {**DEFAULTS, "weeklySchedule": [{"weekday": 1, "course": ""}]})

    def test_read_cloud_catalog_and_resolve_lesson_tracks_new_tab_and_same_tab(self):
        browser = _FakeBrowser([
            {
                "id": "tab-list",
                "type": "page",
                "url": "https://ylb.cpu.edu.cn/TeachingCenterStudentWeb/index.html#/teacherVideoResource.htm",
                "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/tab-list",
            }
        ])

        class _FakeClient:
            def __init__(self, ws_url):
                self.ws_url = ws_url

            def close(self):
                pass

            def call(self, method, params=None):
                expr = (params or {}).get("expression", "")
                if "el-pagination__sizes" in expr and "lessons" in expr:
                    return {
                        "result": {
                            "value": {
                                "hash": "#/teacherVideoResource.htm",
                                "semester": "2026-2027第一学期",
                                "selectedCourse": "形势与政策",
                                "courses": ["形势与政策", "高等代数"],
                                "lessons": [
                                    {"index": 0, "title": "【第14周】 2026-12-02 星期三 第6节次", "room": "E507", "classes": "生统26205701班"},
                                ],
                            }
                        }
                    }
                if "findAndClick" in expr or "interestItem" in expr:
                    browser._pages_list.append({
                        "id": "tab-play",
                        "type": "page",
                        "url": "https://ylb.cpu.edu.cn/TeachingCenterStudentWeb/index.html#/fullpage/videoDetail.htm?id=abc",
                        "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/tab-play",
                    })
                    return {"result": {"value": True}}
                return {"result": {"value": True}}

        cat = read_cloud_catalog(browser, tab_id="tab-list", client_factory=_FakeClient)
        self.assertEqual(cat["semester"], "2026-2027第一学期")
        self.assertEqual(cat["courses"], ["形势与政策", "高等代数"])
        self.assertEqual(cat["lessons"][0]["week"], "第14周")
        self.assertEqual(cat["lessons"][0]["section"], "第6节次")

        sample_track = Track(0, 1280, 720, 12.0, True, "https://ylbvod59.cpu.edu.cn:7001/a.mp4")
        closed = []
        play_id, found = resolve_lesson_tracks(
            browser,
            "tab-list",
            "形势与政策",
            "【第14周】 2026-12-02 星期三 第6节次",
            "E507",
            client_factory=_FakeClient,
            tracks_fn=lambda _b, tid: [sample_track] if tid == "tab-play" else [],
            close_tab_fn=lambda _b, tid: closed.append(tid),
        )
        self.assertEqual(play_id, "tab-play")
        self.assertEqual(len(found), 1)
        self.assertEqual(closed, ["tab-play"])

    def test_catalog_js_pagination_collects_all_pages_and_clicks_page2_lesson(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        read_js = _READ_CATALOG_JS.replace("__TARGET_COURSE__", json.dumps("形势与政策"))
        click_js = (
            _CLICK_LESSON_JS
            .replace("__TARGET_TITLE__", json.dumps("【第3周】 2026-09-17 星期三 第6节次"))
            .replace("__TARGET_ROOM__", json.dumps("E507"))
        )
        harness = f"""
const assert = require('assert');
function makeEl(tag, cls = '', text = '') {{
  const node = {{
    tag,
    className: cls,
    _text: text,
    _value: '',
    _children: [],
    _parent: null,
    _attrs: {{}},
    _disabled: false,
    classList: {{
      contains: (c) => node.className.split(/\\s+/).includes(c),
    }},
    get value() {{ return this._value; }},
    set value(v) {{ this._value = v; }},
    get disabled() {{ return this._disabled; }},
    get innerText() {{ return this._text; }},
    get textContent() {{ return this._text; }},
    getAttribute(k) {{ return this._attrs[k] || null; }},
    append(...kids) {{
      for (const k of kids) {{
        k._parent = this;
        this._children.push(k);
      }}
    }},
    closest(sel) {{
      let cur = this;
      while (cur) {{
        if (matchesSingle(cur, sel)) return cur;
        cur = cur._parent;
      }}
      return null;
    }},
    querySelector(sel) {{ return this.querySelectorAll(sel)[0] || null; }},
    querySelectorAll(sel) {{
      const out = [];
      const walk = (n) => {{
        for (const ch of (n._children || [])) {{
          ch._parent = n;
          if (matches(ch, sel)) out.push(ch);
          walk(ch);
        }}
      }};
      walk(this);
      return out;
    }},
    click() {{ if (this._onClick) this._onClick(); }},
    blur() {{}},
  }};
  return node;
}}
function matchesSingle(el, token) {{
  if (token.startsWith('li.')) {{
    return el.tag === 'li' && token.slice(3).split('.').every((c) => el.classList.contains(c));
  }}
  if (token.startsWith('input.')) {{
    return el.tag === 'input' && token.slice(6).split('.').every((c) => el.classList.contains(c));
  }}
  if (token.startsWith('button.')) {{
    return el.tag === 'button' && token.slice(7).split('.').every((c) => el.classList.contains(c));
  }}
  if (token.startsWith('.')) {{
    return token.slice(1).split('.').every((c) => el.classList.contains(c));
  }}
  return el.tag === token;
}}
function matches(el, sel) {{
  const parts = sel.split(',').map((s) => s.trim());
  for (const part of parts) {{
    const tokens = part.split(/\\s+/);
    if (!matchesSingle(el, tokens[tokens.length - 1])) continue;
    let cur = el._parent;
    let idx = tokens.length - 2;
    while (idx >= 0 && cur) {{
      if (matchesSingle(cur, tokens[idx])) idx--;
      cur = cur._parent;
    }}
    if (idx < 0) return true;
  }}
  return false;
}}

const totalLessons = Array.from({{ length: 14 }}, (_, i) => ({{
  title: `【第${{14 - i}}周】 2026-09-${{String(16 + (i % 10)).padStart(2, '0')}} 星期三 第6节次`,
  room: 'E507',
  classes: '生统26205701班',
}}));

let currentPage = 1;
let clickedLesson = null;

function buildCards() {{
  const start = (currentPage - 1) * pageSize;
  const slice = totalLessons.slice(start, start + pageSize);
  return slice.map((item) => {{
    const card = makeEl('div', 'interestItem');
    const vn = makeEl('div', 'videoName', item.title);
    const rm = makeEl('div', 'room_name_dev', item.room);
    const gp = makeEl('div', 'group_name_dev', item.classes);
    vn._onClick = () => {{ clickedLesson = item.title; }};
    card._children = [vn, rm, gp];
    return card;
  }});
}}

const root = makeEl('div', 'root');
const semSel = makeEl('div', 'el-select');
const semInp = makeEl('input', 'el-input__inner');
semInp.value = '2026-2027第一学期';
semSel._children = [semInp];

const crsSel = makeEl('div', 'el-select');
const crsInp = makeEl('input', 'el-input__inner');
crsInp.value = '形势与政策';
crsSel._children = [crsInp];

const dd = makeEl('div', 'el-select-dropdown');
const ddList = makeEl('ul', 'el-select-dropdown__list');
const li1 = makeEl('li', 'el-select-dropdown__item', '形势与政策');
const li2 = makeEl('li', 'el-select-dropdown__item', '高等代数');
ddList._children = [li1, li2];
dd._children = [ddList];

const sizeDd = makeEl('div', 'el-select-dropdown');
const sizeList = makeEl('ul', 'el-select-dropdown__list');
const sz10 = makeEl('li', 'el-select-dropdown__item', '10条/页');
const sz12 = makeEl('li', 'el-select-dropdown__item', '12条/页');
let pageSize = 10;
sz12._onClick = () => {{ pageSize = 12; syncPager(); }};
sizeList._children = [sz10, sz12];
sizeDd._children = [sizeList];

const pag = makeEl('div', 'el-pagination');
const sizesWrap = makeEl('span', 'el-pagination__sizes');
const sizesSel = makeEl('div', 'el-select');
const sizesInp = makeEl('input', 'el-input__inner');
sizesInp.value = '10条/页';
sizesSel._children = [sizesInp];
sizesWrap._children = [sizesSel];

const pager = makeEl('ul', 'el-pager');
const p1 = makeEl('li', 'number active', '1');
const p2 = makeEl('li', 'number', '2');
p1._onClick = () => {{ currentPage = 1; syncPager(); }};
p2._onClick = () => {{ currentPage = 2; syncPager(); }};
pager._children = [p1, p2];

const nextBtn = makeEl('button', 'btn-next');
nextBtn._onClick = () => {{ if (currentPage < 2) {{ currentPage += 1; syncPager(); }} }};
const prevBtn = makeEl('button', 'btn-prev');
prevBtn._onClick = () => {{ if (currentPage > 1) {{ currentPage -= 1; syncPager(); }} }};
pag._children = [sizesWrap, pager, prevBtn, nextBtn];

function syncPager() {{
  p1.className = currentPage === 1 ? 'number active' : 'number';
  p2.className = currentPage === 2 ? 'number active' : 'number';
  nextBtn._disabled = currentPage >= 2;
  prevBtn._disabled = currentPage <= 1;
  root._children = [semSel, crsSel, dd, sizeDd, ...buildCards(), pag];
}}
syncPager();

global.location = {{ hash: '#/teacherVideoResource.htm' }};
global.getComputedStyle = () => ({{ display: 'block', visibility: 'visible' }});
global.document = {{
  body: {{ click() {{}} }},
  querySelector: (sel) => root.querySelector(sel),
  querySelectorAll: (sel) => root.querySelectorAll(sel),
}};

(async () => {{
  const catalog = await ({read_js});
  assert.strictEqual(pageSize, 12, 'should expand .el-pagination__sizes before paging');
  assert.strictEqual(catalog.lessons.length, 14);
  assert.strictEqual(currentPage, 1, 'should return to page 1 after collecting all pages');
  assert.strictEqual(catalog.lessons[11].title, '【第3周】 2026-09-17 星期三 第6节次');

  const ok = await ({click_js});
  assert.strictEqual(ok, true);
  assert.strictEqual(clickedLesson, '【第3周】 2026-09-17 星期三 第6节次');
}})().catch((err) => {{ console.error(err); process.exit(1); }});
"""
        proc = subprocess.run(
            ["node", "-e", harness],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_run_offline_pipeline_cloud_lesson_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            videos_dir = home / "videos"
            models_dir = home / "models"
            sample_mp4 = make_synthetic_mp4(root / "cloud_lesson.mp4", duration=4.0, fps=4)

            engine = Engine(home / "notes", dict(DEFAULTS))
            media_registry = MediaRegistry(home / "media_registry.json")
            fingerprints = FingerprintIndex(home / "fingerprints.json")
            speed_history = SpeedHistory(home / "speed_history.json")
            policies = build_resource_policies()

            browser = _FakeBrowser([
                {
                    "id": "tab-list",
                    "type": "page",
                    "url": "https://ylb.cpu.edu.cn/TeachingCenterStudentWeb/index.html#/teacherVideoResource.htm",
                    "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/tab-list",
                }
            ])

            class _FakeClient:
                def __init__(self, ws_url):
                    self.ws_url = ws_url

                def close(self):
                    pass

                def call(self, method, params=None):
                    expr = (params or {}).get("expression", "")
                    if "el-pagination__sizes" in expr and "lessons" in expr:
                        return {
                            "result": {
                                "value": {
                                    "hash": "#/teacherVideoResource.htm",
                                    "semester": "2026-2027第一学期",
                                    "selectedCourse": "药理学",
                                    "courses": ["药理学"],
                                    "lessons": [
                                        {
                                            "index": 0,
                                            "title": "【第14周】 2026-12-02 星期三 第6节次",
                                            "room": "E507",
                                            "classes": "药学2601班",
                                        }
                                    ],
                                }
                            }
                        }
                    if "findAndClick" in expr:
                        browser._pages_list.append({
                            "id": "tab-play",
                            "type": "page",
                            "url": "https://ylb.cpu.edu.cn/TeachingCenterStudentWeb/index.html#/fullpage/videoDetail.htm?id=xyz",
                            "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/tab-play",
                        })
                        return {"result": {"value": True}}
                    return {"result": {"value": True}}

            sample_track = Track(0, 320, 180, 4.0, True, "https://ylbvod59.cpu.edu.cn:7001/lesson14.mp4")
            stages: list[tuple[str, str, float, str]] = []

            def fake_download(track, dest_dir, *, progress=None, cancelled=None, reuse_existing=True):
                self.assertFalse(cancelled())
                target = Path(dest_dir) / "downloaded_lesson14.mp4"
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sample_mp4, target)
                if progress:
                    size = target.stat().st_size
                    progress(size, size)
                return target

            with (
                patch("replay_companion.cloud_catalog.CDPClient", _FakeClient),
                patch("replay_companion.cloud_catalog.read_video_tracks", return_value=[sample_track]),
                patch("replay_companion.cloud_catalog._default_close_tab"),
                patch("replay_companion.offline_pipeline.download_cloud_track", side_effect=fake_download),
            ):
                result = run_offline_pipeline(
                    engine=engine,
                    media_registry=media_registry,
                    fingerprints=fingerprints,
                    speed_history=speed_history,
                    models_dir=models_dir,
                    videos_dir=videos_dir,
                    params={
                        "course": "药理学",
                        "mode": "fast_text",
                        "sourceKind": "cloud_lesson",
                        "tabId": "tab-list",
                        "lessonTitle": "【第14周】 2026-12-02 星期三 第6节次",
                        "lessonRoom": "E507",
                        "semester": "2026-2027第一学期",
                        "week": "第14周",
                        "section": "第6节次",
                        "keepVideo": True,
                        "skipNote": True,
                    },
                    policy=policies["balanced"],
                    on_stage=lambda k, s, p, d: stages.append((k, s, p, d)),
                    browser=browser,
                    asr_fn=lambda wav_p, s0, s1: [f"[{s0:.2f}s] 受体激动药与拮抗药作用机制"],
                )

            sid = result["sessionId"]
            self.assertEqual(result["course"], "药理学")
            self.assertEqual(result["transcriptCount"], 1)
            session_meta = read(home / "notes" / sid / "session.json")
            self.assertEqual(session_meta["source"], "offline_cloud")
            self.assertEqual(session_meta["semester"], "2026-2027第一学期")
            self.assertEqual(session_meta["week"], "第14周")
            self.assertEqual(session_meta["section"], "第6节次")
            self.assertEqual(session_meta["lessonTitle"], "【第14周】 2026-12-02 星期三 第6节次")
            self.assertTrue(any(k == "download" and s == "done" for k, s, _p, _d in stages))
            self.assertIsNotNone(media_registry.resolve_file(sid))

    def test_http_schedule_match_and_cloud_batch_endpoints(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            server, engine, _state = make_server(home, 0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            headers = {"Origin": base, "X-Lecture": "1"}
            try:
                with httpx.Client(base_url=base, headers=headers, timeout=15.0, trust_env=False) as client:
                    save_res = client.post("/api/settings", json={
                        "baseURL": DEFAULTS["baseURL"],
                        "model": DEFAULTS["model"],
                        "weeklySchedule": [
                            {"weekday": 3, "section": "第5-6节", "course": "药理学", "templateId": "pharmacy"},
                        ],
                    })
                    self.assertEqual(save_res.status_code, 200, save_res.text)
                    self.assertEqual(len(save_res.json()["settings"]["weeklySchedule"]), 1)

                    match_res = client.post("/api/schedule-match", json={
                        "text": "【第14周】 2026-12-02 星期三 第6节次",
                    })
                    self.assertEqual(match_res.status_code, 200)
                    self.assertTrue(match_res.json()["matched"])
                    self.assertEqual(match_res.json()["course"], "药理学")

                    fake_cat = {
                        "tabId": "tab-list",
                        "semester": "2026-2027第一学期",
                        "selectedCourse": "形势与政策",
                        "courses": ["形势与政策"],
                        "lessons": [
                            {"index": 0, "title": "【第14周】 2026-12-02 星期三 第6节次", "room": "E507", "week": "第14周", "section": "第6节次"},
                        ],
                    }
                    with patch("replay_companion.__main__.read_cloud_catalog", return_value=fake_cat):
                        cat_res = client.post("/api/cloud-catalog", json={"tabId": "tab-list"})
                        self.assertEqual(cat_res.status_code, 200)
                        self.assertEqual(cat_res.json()["selectedCourse"], "形势与政策")

                    bad_batch = client.post("/api/cloud-batch-enqueue", json={"course": "形势与政策", "lessons": []})
                    self.assertEqual(bad_batch.status_code, 400)

                    batch_res = client.post("/api/cloud-batch-enqueue", json={
                        "tabId": "tab-list",
                        "course": "形势与政策",
                        "semester": "2026-2027第一学期",
                        "mode": "assets_only",
                        "lessons": fake_cat["lessons"],
                    })
                    self.assertEqual(batch_res.status_code, 200, batch_res.text)
                    tasks = batch_res.json()["tasks"]
                    self.assertEqual(len(tasks), 1)
                    self.assertEqual(tasks[0]["week"], "第14周")
                    self.assertEqual(tasks[0]["section"], "第6节次")
                    time.sleep(0.1)
            finally:
                server.shutdown()
                server.server_close()

    def test_frontend_cloud_catalog_preserves_course_on_empty_tab_title(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  value = '';
  textContent = '';
  children = [];
  dataset = {};
  options = [];
  classList = { toggle() {}, add() {}, remove() {} };
  replaceChildren(...items) { this.children = items; this.options = items; }
  append(item) { this.children.push(item); }
  add(opt) { this.options.push(opt); this.children.push(opt); if (this.options.length === 1) this.value = opt.value; }
  setAttribute(k, v) { this[k] = v; }
  addEventListener(name, cb) { this['on_' + name] = cb; }
}
const nodes = {};
const get = (id) => nodes[id] ||= new Element();
function Option(text, value) { return { text, value: value === undefined ? text : value }; }

const ctx = {
  Option,
  document: {
    getElementById: get,
    createElement: () => new Element(),
    querySelectorAll: () => [],
    querySelector: () => null,
    addEventListener() {},
    documentElement: { dataset: {} },
  },
  window: {
    markdownit: () => ({ disable() { return this; }, inline: { ruler: { before() {} } }, renderer: { rules: {} } }),
    matchMedia: () => ({ matches: false, addEventListener() {} }),
  },
  localStorage: { getItem: () => null, setItem() {} },
  setTimeout: () => 0,
  clearTimeout: () => {},
  toast: () => {},
};
const app = fs.readFileSync('web/app.js', 'utf8');
vm.runInNewContext(app.replace(/\nboot\(\)\s*$/, ''), ctx);

vm.runInNewContext(`
  state.config = { noteTemplate: 'standard', weeklySchedule: [] };
  state.templates = [
    { id: 'standard', builtin: true, name: '标准' },
    { id: 'math', builtin: true, name: '数理推导' },
    { id: 'cram', builtin: true, name: '考前速记' },
  ];
  state.dashEntry = 'cloud_offline';
  state.selectedTab = 'tab-list';
  state.tabMap = new Map([['tab-list', { id: 'tab-list', title: '教学中心', rank: 1 }]]);
`, ctx);

ctx.api = async (action, data) => {
  if (action === 'browser-title') return { title: '教学中心' };
  if (action === 'cloud-catalog') {
    if (data.course === '高等代数') {
      return {
        tabId: 'tab-list',
        semester: '2026-2027第一学期',
        selectedCourse: '高等代数',
        courses: ['形势与政策', '高等代数'],
        lessons: [
          { index: 0, title: '【第14周】 2026-12-02 星期三 第6节次', week: '第14周', weekMeta: '第14周 星期三', section: '第6节次', room: 'E507' },
        ],
      };
    }
    return {
      tabId: 'tab-list',
      semester: '2026-2027第一学期',
      selectedCourse: '形势与政策',
      courses: ['形势与政策', '高等代数'],
      lessons: [
        { index: 0, title: '【第14周】 2026-12-02 星期三 第6节次', week: '第14周', weekMeta: '第14周 星期三', section: '第6节次', room: 'E507' },
      ],
    };
  }
  if (action === 'schedule-match') {
    return {
      matched: data.text.includes('星期三'),
      course: '药理学',
      templateId: '',
      week: '第14周',
      weekMeta: '第14周 星期三',
      weekdayLabel: '星期三',
      section: '第6节次',
    };
  }
  return {};
};

(async () => {
  await ctx.loadCloudCatalog('');
  assert.equal(get('offCourse').value, '形势与政策');
  // Simulate 2-second poll calling renderTabs / syncCourseNameFromTab on empty portal title "教学中心"
  ctx.renderTabs({ tabs: [{ id: 'tab-list', title: '教学中心', rank: 1 }], portal: 'library', proxyHint: '' });
  assert.equal(get('offCourse').value, '形势与政策', 'empty tab title must not wipe out offCourse');

  // Bind events and switch offCatalogCourse to 高等代数
  ctx.bindEvents();
  get('offCatalogCourse').value = '高等代数';
  get('offCatalogCourse').on_change({ target: get('offCatalogCourse') });
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(get('offCourse').value, '高等代数');
  assert.equal(get('offTemplate').value, 'math');
  const meta = vm.runInNewContext('state.matchedLessonMeta', ctx);
  assert.equal(meta.week, '第14周');
  assert.equal(meta.section, '第6节次');
})().catch((err) => { console.error(err); process.exit(1); });
"""
        proc = subprocess.run(
            ["node", "-e", script],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)



if __name__ == "__main__":
    unittest.main()
