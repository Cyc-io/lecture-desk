'use strict'

const $ = id => document.getElementById(id)
const qs = (sel, root = document) => root.querySelector(sel)
const qsa = (sel, root = document) => [...root.querySelectorAll(sel)]

const PROVIDER_TEMPLATES = {
  'OpenAI 兼容中转站（自定义）': '',
  'DeepSeek': 'https://api.deepseek.com/v1',
  '阿里百炼 · 北京': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
  '硅基流动': 'https://api.siliconflow.cn/v1',
  '智谱 GLM': 'https://open.bigmodel.cn/api/paas/v4',
  'OpenAI · GPT': 'https://api.openai.com/v1',
  'Gemini · OpenAI 兼容': 'https://generativelanguage.googleapis.com/v1beta/openai',
}

const PORTAL_MESSAGES = {
  loading: '正在登录云课堂。若回调页停留超过 60 秒，将在原标签页尝试打开学生首页一次。',
  recovering: '正在原窗口重新打开学生首页，请等待学校完成跳转。',
  stalled: '已尝试恢复一次。若仍卡住，请关闭卡住的标签页后重新打开云课堂。',
  home: '请在云课堂首页点击「课堂实录」，打开要录制的课程。',
  library: '已进入课堂实录列表，请选好周次和节次并点开视频后再挂课。',
}

const NOTE_STATUS_LABELS = {
  ready: ['已有笔记', 'ok'],
  transcribed: ['已转写', 'info'],
  recorded: ['已录制', 'warn'],
  empty: ['空记录', ''],
}

const FIELD_LABELS = {
  note: '笔记',
  transcript: '逐字稿',
  ocr: '课件/OCR',
  course: '课程',
  teacher: '教师',
  tag: '标签',
}

// ------------------------------------------------------------------
// Global Application State (strictly hydrated from real backend)
// ------------------------------------------------------------------
const state = {
  view: 'dashboard',
  appVersion: '',
  config: null,
  keyStatus: null,
  presets: {},
  templates: [],
  preferences: {
    notificationsEnabled: true,
    theme: 'system',
    onboardingCompleted: false,
    experimentalMultiCourse: false,
  },
  modelStatus: null,
  status: null,
  sessions: [],
  trash: [],
  showingTrash: false,
  searchField: '',
  searchQuery: '',
  currentSession: null, // full library/session payload
  editorDirty: false,
  editorOriginal: '',
  selectedVersion: null,
  pendingConflict: null,
  windowMap: new Map(),
  tabMap: new Map(),
  selectedTab: '',
  region: null,
  importing: false,
  userEditedCourse: false,
  notifCursor: 0,
  notifications: [],
  lastStatusError: null,
  wasRecording: false,
  wasGenerating: false,
  pollTick: 0,
  onbStep: 1,
  cleanupToken: null,
  exportHistory: [],
  confirmAction: null,
  metaTargetSid: null,
  genTarget: null,
}

// ------------------------------------------------------------------
// Safe API Client & Utilities
// ------------------------------------------------------------------
async function api(action, data = {}, {allowConflict = false} = {}) {
  const response = await fetch('/api/' + action, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Lecture': '1'},
    body: JSON.stringify(data),
  })
  let payload = {}
  try {
    payload = await response.json()
  } catch {
    payload = {}
  }
  if (response.status === 409 && allowConflict) {
    return {conflict: true, status: 409, data: payload}
  }
  if (!response.ok) {
    const err = new Error(payload.error || `请求失败（HTTP ${response.status}）`)
    err.status = response.status
    err.payload = payload
    throw err
  }
  return payload
}

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag)
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue
    if (k === 'className') node.className = v
    else if (k === 'text') node.textContent = v
    else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v)
    else if (k === 'dataset' && typeof v === 'object') Object.assign(node.dataset, v)
    else node.setAttribute(k, v === true ? '' : String(v))
  }
  const items = Array.isArray(children) ? children : [children]
  for (const child of items) {
    if (child === undefined || child === null || child === false) continue
    node.append(typeof child === 'string' ? document.createTextNode(child) : child)
  }
  return node
}

function svgIcon(id, extraClass = '') {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  svg.setAttribute('class', extraClass ? `icon ${extraClass}` : 'icon')
  const use = document.createElementNS('http://www.w3.org/2000/svg', 'use')
  use.setAttribute('href', '#' + id)
  svg.append(use)
  return svg
}

function toast(message, kind = 'info') {
  const text = message instanceof Error ? message.message : String(message || '')
  if (!text) return
  const stack = $('toastStack')
  const item = el('div', {className: `toast ${kind}`, text, title: '点击关闭', onClick: () => item.remove()})
  stack.append(item)
  setTimeout(() => item.remove(), kind === 'error' ? 5600 : 3600)
}

function formatDuration(seconds) {
  const s = Math.max(0, Math.floor(Number(seconds) || 0))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const rem = s % 60
  if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(rem).padStart(2, '0')}`
  return `${String(m).padStart(2, '0')}:${String(rem).padStart(2, '0')}`
}

function formatBytes(bytes) {
  const n = Number(bytes)
  if (!Number.isFinite(n) || n < 0) return '--'
  if (n < 1024) return `${n} B`
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`
  return `${(n / 1024 ** 3).toFixed(2)} GB`
}

function formatDateTime(iso) {
  if (!iso || typeof iso !== 'string') return ''
  return iso.slice(0, 16).replace('T', ' ')
}

function triggerDownload(url, filename) {
  const a = document.createElement('a')
  a.href = url
  if (filename) a.download = filename
  document.body.append(a)
  a.click()
  a.remove()
}

// ------------------------------------------------------------------
// Safe Markdown + KaTeX Engine
// ------------------------------------------------------------------
const md = window.markdownit({html: false, linkify: false, typographer: false})
  .disable(['image', 'link', 'autolink'])

md.inline.ruler.before('escape', 'math', (s, silent) => {
  const start = s.pos
  const open = ['$$', '$', '\\(', '\\['].find(v => s.src.startsWith(v, start))
  if (!open) return false
  const close = ({'\\(': '\\)', '\\[': '\\]'})[open] || open
  let end = s.src.indexOf(close, start + open.length)
  while (end > 0 && s.src[end - 1] === '\\') end = s.src.indexOf(close, end + 1)
  if (end <= start + open.length || end + close.length > s.posMax) return false
  if (!silent) {
    const token = s.push('math', '', 0)
    token.content = s.src.slice(start + open.length, end)
    token.meta = open === '$$' || open === '\\['
  }
  s.pos = end + close.length
  return true
})

md.renderer.rules.math = (tokens, i) => window.katex.renderToString(tokens[i].content, {
  displayMode: tokens[i].meta,
  throwOnError: false,
  trust: false,
  maxSize: 20,
  maxExpand: 500,
})

function renderMarkdownSafe(target, markdown, {interactiveCitations = false} = {}) {
  target.innerHTML = md.render(markdown || '')
  if (!interactiveCitations) return
  const citeRe = /(\[(?:课堂|PPT|用户打点|课件|OCR)\s+[^\]\n]+\])/g
  const walker = document.createTreeWalker(target, NodeFilter.SHOW_TEXT)
  const nodes = []
  while (walker.nextNode()) {
    const n = walker.currentNode
    if (n.parentElement?.closest('.katex, code, pre, button')) continue
    if (citeRe.test(n.data)) nodes.push(n)
    citeRe.lastIndex = 0
  }
  for (const node of nodes) {
    const parts = node.data.split(citeRe)
    if (parts.length <= 1) continue
    const frag = document.createDocumentFragment()
    for (const part of parts) {
      if (!part) continue
      if (part.startsWith('[') && part.endsWith(']')) {
        const btn = el('button', {
          type: 'button',
          className: 'cite-chip',
          text: part.slice(1, -1),
          title: '点击定位到对应课堂来源',
          onClick: () => jumpToCitation(part),
        })
        frag.append(btn)
      } else {
        frag.append(document.createTextNode(part))
      }
    }
    node.replaceWith(frag)
  }
}

// ------------------------------------------------------------------
// Theme & Navigation Router
// ------------------------------------------------------------------
function applyTheme(mode) {
  const prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches
  const effective = mode === 'system' ? (prefersDark ? 'dark' : 'light') : mode
  document.documentElement.dataset.theme = effective
  const iconUse = qs('use', $('themeToggleIcon'))
  if (iconUse) iconUse.setAttribute('href', effective === 'dark' ? '#ic-sun' : '#ic-moon')
  if ($('prefTheme')) $('prefTheme').value = mode
}

if (window.matchMedia) {
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => {
    if (state.preferences.theme === 'system') applyTheme('system')
  })
}

function navigate(view) {
  if (state.view === 'editor' && state.editorDirty && view !== 'editor') {
    if (!window.confirm('当前编辑器有未保存的笔记更改，确定离开吗？')) return
    state.editorDirty = false
  }
  state.view = view
  for (const v of qsa('.view')) v.classList.toggle('active', v.id === 'view-' + view)
  for (const b of qsa('#mainNav .nav-item')) b.classList.toggle('active', b.dataset.view === view)
  const activeEl = $('view-' + view)
  $('pageHeading').textContent = activeEl?.dataset.title || '工作台'
  $('appShell').classList.remove('sidebar-open')

  if (view === 'library') refreshLibrary().catch(err => toast(err, 'error'))
  if (view === 'tasks') refreshWindows().catch(() => {})
  if (view === 'settings') renderSettingsView()
  if (view === 'reader' && state.currentSession) renderReader()
  if (view === 'editor' && state.currentSession) renderEditor()
}

// ------------------------------------------------------------------
// Privacy Hint & Security Status Helpers
// ------------------------------------------------------------------
function destinationPayload() {
  return {
    baseURL: state.config.baseURL,
    model: state.config.model,
    vision: Boolean(state.config.vision),
  }
}

function updatePrivacyHints() {
  if (!state.config) return
  const ks = state.keyStatus || {}
  const defaultUrl = PROVIDER_TEMPLATES['阿里百炼 · 北京']
  const material = state.config.vision ? '逐字稿、打点、课件文字和 PPT 关键帧' : '逐字稿、打点和课件文字'
  const buildMsg = autoChecked => {
    if (ks.needsMigration && !ks.protected) {
      return '检测到旧版明文密钥，请前往「设置与诊断」一键迁移至 Windows DPAPI 保护存储后再调用模型。'
    }
    if (!state.config.hasKey && state.config.baseURL === defaultUrl && autoChecked) {
      return '尚未配置 API Key。播完将保留本地录音与逐字稿，生成笔记前请先完成模型设置。'
    }
    return autoChecked
      ? `播完将把${material}发送至 ${state.config.baseURL}（${state.config.model}），音频始终留在本机。`
      : '播完自动停录，所有素材仅保存在本机。'
  }
  $('dashPrivacyHint').textContent = buildMsg($('dashAutoGen').checked)
  $('taskPrivacyHint').textContent = buildMsg($('taskAutoGen').checked)
}

function updateTopSecurityIndicators() {
  const ks = state.keyStatus || {}
  const pill = $('topKeyPill')
  const text = $('topKeyText')
  let needsAttention = false
  if (ks.needsMigration && !ks.protected) {
    text.textContent = '密钥待迁移'
    pill.style.borderColor = 'var(--warning)'
    pill.style.color = 'var(--warning)'
    needsAttention = true
  } else if (ks.endpointMatches === false) {
    text.textContent = '地址已变更'
    pill.style.borderColor = 'var(--warning)'
    pill.style.color = 'var(--warning)'
    needsAttention = true
  } else if (ks.protected && ks.hasKey) {
    text.textContent = 'DPAPI 已保护'
    pill.style.borderColor = ''
    pill.style.color = ''
  } else if (state.config?.hasKey) {
    text.textContent = '密钥已配置'
    pill.style.borderColor = ''
    pill.style.color = ''
  } else {
    text.textContent = '未配置密钥'
    pill.style.borderColor = ''
    pill.style.color = ''
  }
  $('navSettingsDot').hidden = !needsAttention
}

// ------------------------------------------------------------------
// Global Recovery Banner & Actions
// ------------------------------------------------------------------
function renderRecoveryItems(container, recoveries, compact = false) {
  container.replaceChildren()
  if (!recoveries || !recoveries.length) return
  for (const item of recoveries) {
    const isBrowser = item.source === 'browser'
    const row = el('div', {className: compact ? 'inline-bar full-w' : 'task-item'}, [
      el('div', {className: 'flex-1'}, [
        el('strong', {text: `未完成录制：${item.course}`}),
        el('div', {
          className: 'hint-text',
          text: `${formatDateTime(item.createdAt)} · 已录 ${formatDuration(item.duration || 0)} · ${isBrowser ? '浏览器模式' : '窗口模式'}`
            + (item.playbackTime != null ? ` · 视频进度 ${formatDuration(item.playbackTime)}` : '')
            + (item.resumeCount ? ` · 已续录 ${item.resumeCount} 次` : ''),
        }),
      ]),
      el('div', {className: 'inline-gap'}, [
        el('button', {
          className: 'btn-primary btn-sm',
          text: isBrowser ? '从当前标签页续录' : '从当前选区续录',
          onClick: async () => {
            try {
              if (isBrowser) {
                const tabId = $('taskBrowserTab').value || $('dashBrowserTab').value
                if (!tabId) {
                  navigate('tasks')
                  throw new Error('请先在任务中心打开专用浏览器并选择原课程标签页后再点续录')
                }
                await api('recovery-continue', {sessionId: item.sessionId, tabId})
                toast(`已继续录制《${item.course}》`, 'success')
              } else {
                if (!state.region) {
                  navigate('tasks')
                  activateComposerTab('screen')
                  throw new Error('请先在任务中心重新选择原课程窗口或框选区域后再点续录')
                }
                await api('recovery-continue-screen', {sessionId: item.sessionId, region: state.region})
                toast(`已继续窗口录制《${item.course}》`, 'success')
              }
              await pollNow()
            } catch (err) { toast(err, 'error') }
          },
        }),
        el('button', {
          className: 'btn-secondary btn-sm',
          text: '保留素材生成笔记',
          onClick: async () => {
            if (!window.confirm(`将结束《${item.course}》的待恢复状态，并把已有逐字稿发送至 ${state.config.baseURL}（${state.config.model}）生成笔记。确认继续？`)) return
            try {
              toast(`正在修复音频并生成《${item.course}》笔记…`)
              await api('recovery-notes', {sessionId: item.sessionId, ...destinationPayload()})
              toast(`《${item.course}》笔记已生成`, 'success')
              await refreshLibrary()
              await openSessionInReader(item.sessionId)
            } catch (err) { toast(err, 'error') }
          },
        }),
        el('button', {
          className: 'btn-ghost btn-sm',
          text: '放弃恢复',
          onClick: async () => {
            try {
              const res = await api('recovery-abandon', {sessionId: item.sessionId})
              toast(res.message || '已放弃恢复，原始素材已保留')
              await pollNow()
            } catch (err) { toast(err, 'error') }
          },
        }),
      ]),
    ])
    container.append(row)
  }
}

// ------------------------------------------------------------------
// Live Status Polling & Rendering (Dashboard + Tasks + Sidebar)
// ------------------------------------------------------------------
function renderStatus(s) {
  state.status = s
  const isolated = s.isolatedTasks || []
  const singleRec = Boolean(s.recording)
  const anyRec = singleRec || isolated.length > 0
  const genActive = Boolean(s.generation) || Boolean(s.autoGenerating)

  // Notifications
  if (Array.isArray(s.notificationEvents) && s.notificationEvents.length) {
    for (const ev of s.notificationEvents) {
      if (ev.id > state.notifCursor) state.notifCursor = ev.id
      state.notifications.unshift(ev)
      if (!ev.native) toast(`${ev.title}：${ev.message}`, ev.kind === 'error' ? 'error' : ev.kind === 'warning' ? 'warning' : 'success')
    }
    state.notifications = state.notifications.slice(0, 40)
    $('bellDot').hidden = false
    renderNotificationPopover()
  }

  // Errors from engine
  const errMsg = s.autoError || s.error
  if (errMsg && errMsg !== state.lastStatusError) toast(errMsg, 'error')
  state.lastStatusError = errMsg

  // Refresh library when a recording or generation finishes
  if ((state.wasRecording && !anyRec) || (state.wasGenerating && !genActive)) {
    refreshLibrary().catch(() => {})
    if (state.currentSession) openSessionData(state.currentSession.session_id).catch(() => {})
  }
  state.wasRecording = anyRec
  state.wasGenerating = genActive

  // Sidebar live status
  const dot = $('sidebarDot')
  dot.className = 'status-dot ' + (anyRec ? 'live' : genActive || s.importing ? 'busy' : 'idle')
  if (singleRec) {
    $('sidebarStateLabel').textContent = `录制中 · ${formatDuration(s.elapsed)}`
  } else if (isolated.length) {
    $('sidebarStateLabel').textContent = `并行录课 (${isolated.length} 门)`
  } else if (s.importing) {
    $('sidebarStateLabel').textContent = s.importing
  } else if (s.progress) {
    $('sidebarStateLabel').textContent = s.progress
  } else {
    $('sidebarStateLabel').textContent = '准备就绪'
  }
  const freeBytes = s.storage?.freeBytes
  $('sidebarDiskLabel').textContent = freeBytes != null ? `可用磁盘 ${formatBytes(freeBytes)}` : '磁盘状态未知'

  // Top live pill & nav badge
  const liveCount = (singleRec ? 1 : 0) + isolated.length
  const navBadge = $('navTaskBadge')
  if (liveCount > 0) {
    navBadge.hidden = false
    navBadge.textContent = String(liveCount)
    $('topLivePill').hidden = false
    $('topLivePill').textContent = singleRec
      ? `● 录制中 ${formatDuration(s.elapsed)}`
      : `● 并行录课 ${isolated.length} 门`
  } else {
    navBadge.hidden = true
    $('topLivePill').hidden = true
  }

  // Dashboard metrics
  $('metricRecording').textContent = singleRec
    ? `单课录制 · ${formatDuration(s.elapsed)}`
    : isolated.length
      ? `独立并行 · ${isolated.length} 门`
      : genActive ? 'AI 生成中' : '空闲'
  $('metricRecordingSub').textContent = singleRec
    ? `${s.session?.course || ''} · 板书 ${s.boardCount} 张`
    : isolated.length
      ? isolated.map(t => t.course).join('、')
      : (s.progress || '随时可开启单课挂课或导入 MP4')

  $('metricDisk').textContent = freeBytes != null ? formatBytes(freeBytes) : '--'
  const diskStateMap = {ok: '空间充足', low: '空间偏低，建议清理缓存', critical: '空间不足，已禁止/停止录制', unknown: '无法读取'}
  $('metricDiskSub').textContent = diskStateMap[s.storage?.state || 'unknown'] || ''

  // Recovery Banner & Panel
  const recoveries = s.recoveries || []
  const banner = $('globalRecoveryBanner')
  if (recoveries.length) {
    banner.hidden = false
    renderRecoveryItems(banner, recoveries, true)
    $('taskRecoveryPanel').hidden = false
    renderRecoveryItems($('taskRecoveryList'), recoveries, false)
  } else {
    banner.hidden = true
    $('taskRecoveryPanel').hidden = true
  }

  // Import status indicator
  if (s.importing) {
    $('dashImportState').textContent = s.importing
    $('taskImportProgress').hidden = false
    $('taskImportProgress').textContent = s.importing
  } else if (!state.importing) {
    $('dashImportState').textContent = '填写上方课程名后即可导入'
    $('taskImportProgress').hidden = true
  }

  // Active recording cards in Task Center
  renderActiveRecordingList(s)
  renderGenerationTasks(s)
  if (s.modelDownload) renderModelDownloadState(s.modelDownload)
  if (state.view === 'settings' && s.storage) renderStorageStats(s.storage)

  syncActionButtons()
}

function renderActiveRecordingList(s) {
  const container = $('activeRecordingList')
  container.replaceChildren()
  const items = []
  if (s.recording && s.session) {
    items.push({
      single: true,
      taskId: s.session.sessionId,
      course: s.session.course,
      mode: s.mode === 'browser' ? '单课浏览器挂课 (WASAPI)' : '单课桌面窗口录屏 (WASAPI)',
      elapsed: s.elapsed,
      volume: s.volume,
      boardCount: s.boardCount,
      bookmarks: s.session.bookmarks || [],
      playbackRate: s.playbackRate,
      paused: s.paused,
      videoTime: s.videoTime,
      videoDuration: s.videoDuration,
      warning: s.warning,
      health: s.health || {state: 'healthy', alerts: []},
      isBrowser: s.mode === 'browser',
    })
  }
  for (const t of (s.isolatedTasks || [])) {
    items.push({
      single: false,
      taskId: t.taskId,
      course: t.course,
      mode: '实验性独立音轨隔离 (captureStream)',
      elapsed: t.elapsed,
      volume: t.volume,
      boardCount: t.boardCount,
      bookmarks: t.bookmarks || [],
      playbackRate: t.playbackRate,
      paused: t.paused,
      videoTime: t.videoTime,
      videoDuration: t.videoDuration,
      warning: t.warning,
      health: t.health || {state: 'healthy', alerts: []},
      isBrowser: true,
    })
  }

  $('taskActiveSummary').textContent = items.length ? `正在录制 ${items.length} 门课程` : '当前无活跃录制'
  if (!items.length) {
    container.append(el('p', {className: 'muted-empty', text: '暂无正在进行的录制任务。'}))
    return
  }

  for (const item of items) {
    const hState = item.health?.state || 'healthy'
    const hLabel = hState === 'error' ? '异常' : hState === 'warning' ? '提醒' : '健康'
    const controls = []
    if (!item.single) {
      controls.push(el('button', {
        className: 'btn-secondary btn-sm',
        text: item.paused ? '继续播放' : '暂停',
        onClick: async () => {
          try {
            await api(item.paused ? 'task-resume' : 'task-pause', {taskId: item.taskId})
            await pollNow()
          } catch (err) { toast(err, 'error') }
        },
      }))
      const rateSel = el('select', {className: 'input-sm', 'aria-label': '调速'}, [
        el('option', {value: '1', text: '1×'}),
        el('option', {value: '1.5', text: '1.5×'}),
        el('option', {value: '2', text: '2×'}),
      ])
      rateSel.value = String([1, 1.5, 2].includes(item.playbackRate) ? item.playbackRate : 2)
      rateSel.addEventListener('change', async () => {
        try {
          await api('task-rate', {taskId: item.taskId, speed: Number(rateSel.value)})
          toast(`已请求调整为 ${rateSel.value}×`)
        } catch (err) { toast(err, 'error') }
      })
      controls.push(rateSel)
    }
    controls.push(el('button', {
      className: 'btn-secondary btn-sm',
      text: '打点 · F9',
      onClick: async () => {
        try {
          await api(item.single ? 'bookmark' : 'task-bookmark', item.single ? {} : {taskId: item.taskId})
          toast('已记录打点时间', 'success')
          await pollNow()
        } catch (err) { toast(err, 'error') }
      },
    }))
    controls.push(el('button', {
      className: 'btn-danger btn-sm',
      text: '停止录制',
      onClick: async () => {
        try {
          await api(item.single ? 'stop' : 'task-stop', item.single ? {} : {taskId: item.taskId})
          toast(`已停止录制《${item.course}》`, 'success')
          await pollNow()
          await refreshLibrary()
        } catch (err) { toast(err, 'error') }
      },
    }))

    const meterFill = el('div', {className: 'meter-fill'})
    meterFill.style.width = `${Math.round((item.volume || 0) * 100)}%`

    const card = el('div', {className: 'task-item'}, [
      el('div', {className: 'task-item-head'}, [
        el('div', {className: 'inline-gap'}, [
          el('strong', {text: item.course}),
          el('span', {className: 'badge accent', text: item.mode}),
          el('span', {className: `badge ${hState}`, text: `健康：${hLabel}`}),
        ]),
        el('div', {className: 'inline-gap'}, controls),
      ]),
      el('div', {className: 'task-metrics'}, [
        el('span', {text: `已录 ${formatDuration(item.elapsed)}`}),
        item.isBrowser ? el('span', {
          text: `原视频 ${formatDuration(item.videoTime)}${item.videoDuration ? ' / ' + formatDuration(item.videoDuration) : ''}`,
        }) : null,
        item.isBrowser ? el('span', {
          text: item.paused ? '播放器已暂停' : `实际倍速 ${item.playbackRate ?? '检测中'}×`,
        }) : null,
        el('span', {}, [
          `音量 ${Math.round((item.volume || 0) * 100)}%`,
          el('span', {className: 'meter-bar'}, [meterFill]),
        ]),
        el('span', {text: `PPT 关键帧 ${item.boardCount} 张`}),
        el('span', {text: `打点 ${item.bookmarks.length} 个`}),
      ]),
      item.warning ? el('p', {className: 'hint-text', text: item.warning}) : null,
      (item.health?.alerts?.length)
        ? el('div', {className: 'alert-pill-list'}, item.health.alerts.map(a =>
          el('div', {className: `alert-line ${a.severity}`, text: `• ${a.message}`})))
        : null,
    ])
    container.append(card)
  }
}

function renderGenerationTasks(s) {
  const list = $('generationTaskList')
  list.replaceChildren()
  const activeGen = s.generation
  $('cancelActiveGenBtn').hidden = !activeGen
  const tasks = s.generationTasks || []
  const items = []
  if (activeGen && !tasks.some(t => t.taskId === activeGen.taskId)) {
    items.push({...activeGen, status: 'running'})
  }
  items.push(...tasks)
  if (!items.length) {
    list.append(el('p', {className: 'muted-empty', text: '暂无 AI 笔记生成记录。可在资料库或阅读器中对任意课程发起生成。'}))
    return
  }
  const statusLabels = {
    running: ['生成中', 'running'],
    completed: ['已完成', 'completed'],
    partial: ['部分分段失败', 'partial'],
    conflict: ['存在编辑冲突', 'warn'],
    cancelled: ['已取消', 'warn'],
    failed: ['失败', 'failed'],
  }
  for (const t of items.slice(0, 8)) {
    const [label, cls] = statusLabels[t.status] || [t.status, '']
    const pct = Math.round((t.progress || 0) * 100)
    const actions = []
    if (t.status === 'running') {
      actions.push(el('button', {
        className: 'btn-danger-ghost btn-sm',
        text: '取消',
        onClick: async () => {
          try {
            await api('generate-cancel', {sessionId: t.sessionId})
            toast('已发送取消请求，将在当前请求边界生效')
          } catch (err) { toast(err, 'error') }
        },
      }))
    }
    if (t.status === 'partial') {
      actions.push(el('button', {
        className: 'btn-primary btn-sm',
        text: '仅重试失败分段',
        onClick: async () => {
          try {
            toast('正在重试失败分段…')
            await api('generate-retry-chunks', {sessionId: t.sessionId})
            toast('失败分段重试完成', 'success')
            await refreshLibrary()
            await openSessionInReader(t.sessionId)
          } catch (err) { toast(err, 'error') }
        },
      }))
    }
    if (t.status === 'conflict' && t.conflict) {
      actions.push(el('button', {
        className: 'btn-primary btn-sm',
        text: '处理版本冲突',
        onClick: () => openConflictModal(t.sessionId, t.conflict),
      }))
    }
    if (t.sessionId && (t.status === 'completed' || t.status === 'partial')) {
      actions.push(el('button', {
        className: 'btn-secondary btn-sm',
        text: '阅读笔记',
        onClick: () => openSessionInReader(t.sessionId),
      }))
    }

    const usage = t.usage
    let usageLine = ''
    if (usage) {
      const costStr = usage.cost != null
        ? `${usage.currency === 'CNY' ? '¥' : '$'}${usage.cost.toFixed(4)}${usage.cost_is_estimate ? ' (估算)' : ''}`
        : (usage.cost_unknown_reason || '未配置价格')
      usageLine = `请求 ${usage.request_count} 次 · 输入 ${usage.input_tokens} / 输出 ${usage.output_tokens} tok`
        + (usage.cache_hit_count ? ` · 本地缓存命中 ${usage.cache_hit_count}` : '')
        + ` · 费用 ${costStr}`
    }

    const barFill = el('div', {className: 'progress-fill'})
    barFill.style.width = `${pct}%`

    list.append(el('div', {className: 'task-item'}, [
      el('div', {className: 'task-item-head'}, [
        el('div', {className: 'inline-gap'}, [
          el('strong', {text: t.course || '未命名课程'}),
          el('span', {className: `badge ${cls}`, text: label}),
          el('span', {className: 'tag-subtle', text: `模板：${t.templateId || 'standard'}`}),
        ]),
        el('div', {className: 'inline-gap'}, actions),
      ]),
      t.status === 'running' ? el('div', {className: 'progress-track mt-8'}, [barFill]) : null,
      t.status === 'running' ? el('p', {className: 'hint-text', text: state.status?.progress || `${t.event || '处理中'} (${t.current || 0}/${t.total || 0})`}) : null,
      usageLine ? el('p', {className: 'hint-text', text: usageLine}) : null,
      t.error ? el('p', {className: 'hint-text', text: t.error}) : null,
    ]))
  }
}

function syncActionButtons() {
  const s = state.status || {}
  const singleRec = Boolean(s.recording)
  const isolatedCount = (s.isolatedTasks || []).length
  const anyRec = singleRec || isolatedCount > 0
  const genBusy = Boolean(s.generation) || Boolean(s.autoGenerating)
  const busy = anyRec || genBusy || state.importing
  const multiMode = Boolean(state.preferences.experimentalMultiCourse)

  // Dashboard quick browser start
  $('dashBrowserStart').disabled = state.importing || genBusy || (!singleRec && !$('dashBrowserTab').value) || isolatedCount > 0
  $('dashBrowserStart').textContent = singleRec ? '停止当前录制' : '2. 一键后台挂课'
  $('dashBrowserOpen').disabled = state.importing

  // Task Center browser start
  const hasTaskTab = Boolean($('taskBrowserTab').value)
  $('taskProbeBtn').disabled = !hasTaskTab
  if (multiMode) {
    $('taskBrowserStart').disabled = state.importing || genBusy || singleRec || !hasTaskTab || isolatedCount >= (s.maxIsolatedTasks || 3)
    $('taskBrowserStart').textContent = `添加独立音轨任务 (${isolatedCount}/${s.maxIsolatedTasks || 3})`
  } else {
    $('taskBrowserStart').disabled = state.importing || genBusy || isolatedCount > 0 || (!singleRec && !hasTaskTab)
    $('taskBrowserStart').textContent = singleRec ? '停止单课挂课' : '开始单课后台挂课'
  }

  // Screen & Import buttons
  $('startScreenBtn').disabled = busy || !state.region
  $('dashLocalMp4Btn').disabled = $('dashLinkBtn').disabled = busy
  $('taskLocalMp4Btn').disabled = $('taskLinkBtn').disabled = busy

  // Mode strip labels
  $('toggleExperimentalMulti').checked = multiMode
  $('experimentalWarnText').hidden = !multiMode
  $('taskModeBadge').textContent = multiMode ? '实验性多课独立音轨模式' : '单课稳定模式 (WASAPI)'
  $('taskModeBadge').className = multiMode ? 'badge warn' : 'badge ok'
  $('taskModeDesc').textContent = multiMode
    ? '每门课程从独立浏览器标签页采集 captureStream() 音轨，互不混音；最多 3 路并发，不支持时直接失败不退回系统环回。'
    : '默认使用 Windows WASAPI 系统环回进行单课录制；系统环回会收录默认播放设备的全部声音，且不支持多课同时开启。'
}

// ------------------------------------------------------------------
// Browser Tabs & Windows Sync
// ------------------------------------------------------------------
function syncCourseNameFromTab(tabId) {
  const tab = state.tabMap.get(tabId)
  if (tab && !state.userEditedCourse) {
    const clean = tab.title.replace(/[\\/]/g, ' · ').slice(0, 80)
    $('dashCourse').value = clean
    $('taskCourse').value = clean
  }
}

function renderTabs({tabs, portal}) {
  state.tabMap = new Map((tabs || []).map(t => [t.id, t]))
  if (!state.tabMap.has(state.selectedTab)) state.selectedTab = tabs?.[0]?.id || ''
  const hideHint = !portal || (tabs || []).some(t => t.rank >= 2)
  const msg = PORTAL_MESSAGES[portal] || ''
  for (const id of ['dashPortalHint', 'taskPortalHint']) {
    $(id).hidden = hideHint
    $(id).textContent = msg
  }
  for (const selId of ['dashBrowserTab', 'taskBrowserTab']) {
    const sel = $(selId)
    if (document.activeElement === sel && state.tabMap.has(sel.value)) continue
    sel.replaceChildren(new Option(tabs?.length ? '请选择录播课程标签页…' : '等待在专用浏览器中打开录播课…', ''))
    for (const t of (tabs || [])) sel.add(new Option(t.title, t.id))
    sel.value = state.selectedTab
  }
  if (state.selectedTab) syncCourseNameFromTab(state.selectedTab)
  syncActionButtons()
}

async function refreshWindows() {
  const {windows} = await api('windows')
  const sel = $('windowPick')
  sel.replaceChildren()
  state.windowMap.clear()
  sel.add(new Option(windows.length ? '选择桌面窗口…' : '未检测到可选窗口', ''))
  for (const w of windows) {
    const key = String(w.hwnd)
    state.windowMap.set(key, w)
    sel.add(new Option(`${w.title} (${w.rect[2]}×${w.rect[3]})`, key))
  }
}

async function doImportVideo(course, preset, file, linkUrl) {
  const cleanCourse = (course || '').trim()
  if (!cleanCourse) {
    toast('请先填写课程名称', 'warning')
    return
  }
  state.importing = true
  syncActionButtons()
  toast('正在本地解码提取音频与板书，请保持服务运行…')
  try {
    let result
    if (file) {
      if (!file.size || file.size > 8 * 1024 ** 3) throw new Error('MP4 需为非空且不超过 8 GiB')
      const res = await fetch('/api/file', {
        method: 'POST',
        body: file,
        headers: {
          'X-Lecture': '1',
          'X-Video': encodeURIComponent(JSON.stringify({course: cleanCourse, preset})),
        },
      })
      result = await res.json()
      if (!res.ok) throw new Error(result.error || '导入失败')
    } else {
      const url = (linkUrl || '').trim()
      if (!url) throw new Error('请输入已授权的公网 HTTPS MP4 直链')
      result = await api('link', {course: cleanCourse, preset, url})
    }
    toast(`导入完成 · ${formatDuration(result.duration)} · 板书 ${result.boardCount} 张`, 'success')
    await refreshLibrary()
    await openSessionInReader(result.sessionId)
  } catch (err) {
    toast(err, 'error')
  } finally {
    state.importing = false
    syncActionButtons()
  }
}

// ------------------------------------------------------------------
// Library, Full-Text Search & Trash (View 3)
// ------------------------------------------------------------------
async function refreshLibrary() {
  const [sessRes, trashRes] = await Promise.all([
    api('library/sessions', {includeDeleted: false}),
    api('library/trash', {}),
  ])
  state.sessions = sessRes.sessions || []
  state.trash = trashRes.sessions || []

  $('navLibCount').textContent = String(state.sessions.length)
  $('libTrashCount').textContent = String(state.trash.length)
  const readyCount = state.sessions.filter(s => s.note_status === 'ready').length
  $('metricLibrary').textContent = `${state.sessions.length} 节`
  $('metricLibrarySub').textContent = `已生成 ${readyCount} 份复习笔记`

  renderDashboardRecent()
  renderLibraryList()
}

function renderDashboardRecent() {
  const container = $('dashRecentList')
  container.replaceChildren()
  const recent = state.sessions.slice(0, 6)
  if (!recent.length) {
    container.append(el('p', {className: 'muted-empty', text: '暂无录制或导入记录。打开云课堂挂课或导入本地 MP4 即可开始。'}))
    return
  }
  for (const item of recent) {
    const [stLabel, stCls] = NOTE_STATUS_LABELS[item.note_status] || ['未知', '']
    container.append(el('div', {
      className: 'recent-row',
      onClick: () => openSessionInReader(item.session_id),
    }, [
      el('div', {className: 'recent-row-main'}, [
        el('strong', {text: item.course}),
        el('small', {
          text: [formatDateTime(item.recorded_at), formatDuration(item.duration), item.teacher].filter(Boolean).join(' · '),
        }),
      ]),
      el('div', {className: 'inline-gap'}, [
        ...(item.tags || []).slice(0, 3).map(t => el('span', {className: 'tag-subtle', text: t})),
        el('span', {className: `badge ${stCls}`, text: stLabel}),
      ]),
    ]))
  }
}

function renderLibraryList() {
  const container = $('libSessionList')
  container.replaceChildren()
  const isTrash = state.showingTrash
  $('libListHeading').textContent = isTrash ? '回收站（已软删除课程）' : '全部课程资料'
  $('libListDesc').textContent = isTrash
    ? '回收站中的课程尚未删除原始文件，可随时还原；永久删除将不可恢复地清除整节课目录。'
    : '本地 SQLite FTS5 索引管理，原始录音与 JSON 资料始终保留在 data/notes/。'
  $('libTrashToggle').classList.toggle('btn-secondary', isTrash)

  let items = isTrash ? [...state.trash] : [...state.sessions]
  const courseFilter = $('libFilterCourse').value.trim().toLowerCase()
  const tagFilter = $('libFilterTag').value.split(/[,，]/).map(s => s.trim().toLowerCase()).filter(Boolean)
  const startFilter = $('libFilterStart').value
  const endFilter = $('libFilterEnd').value
  const favOnly = $('libFavOnly').checked

  items = items.filter(item => {
    if (courseFilter && !String(item.course || '').toLowerCase().includes(courseFilter)) return false
    if (favOnly && !item.favorite) return false
    if (startFilter && (item.recorded_at || '').slice(0, 10) < startFilter) return false
    if (endFilter && (item.recorded_at || '').slice(0, 10) > endFilter) return false
    if (tagFilter.length) {
      const lowered = new Set((item.tags || []).map(t => t.toLowerCase()))
      if (!tagFilter.every(t => lowered.has(t))) return false
    }
    return true
  })

  $('libTotalLabel').textContent = `${items.length} 节课程`
  if (!items.length) {
    container.append(el('p', {className: 'muted-empty', text: isTrash ? '回收站为空。' : '未找到匹配的课程记录。'}))
    return
  }

  for (const item of items) {
    const [stLabel, stCls] = NOTE_STATUS_LABELS[item.note_status] || ['未知', '']
    const metaParts = [
      formatDateTime(item.recorded_at),
      formatDuration(item.duration),
      item.semester,
      item.teacher,
      item.week,
      item.section,
      item.note_version ? `v${item.note_version}` : null,
    ].filter(Boolean)

    const actions = []
    if (!isTrash) {
      actions.push(el('button', {
        className: 'btn-primary btn-sm',
        text: '阅读',
        onClick: () => openSessionInReader(item.session_id),
      }))
      actions.push(el('button', {
        className: 'btn-secondary btn-sm',
        text: '编辑/导出',
        onClick: () => openSessionInEditor(item.session_id),
      }))
      actions.push(el('button', {
        className: 'btn-ghost btn-sm',
        text: '元信息',
        onClick: () => openMetadataModal(item),
      }))
      actions.push(el('button', {
        className: 'icon-btn',
        title: '移入回收站',
        'aria-label': '移入回收站',
        onClick: async () => {
          try {
            await api('library/delete', {sessionId: item.session_id})
            toast(`《${item.course}》已移入回收站`)
            if (state.currentSession?.session_id === item.session_id) state.currentSession = null
            await refreshLibrary()
          } catch (err) { toast(err, 'error') }
        },
      }, [svgIcon('ic-trash')]))
    } else {
      actions.push(el('button', {
        className: 'btn-secondary btn-sm',
        text: '还原课程',
        onClick: async () => {
          try {
            await api('library/trash-restore', {sessionId: item.session_id})
            toast(`《${item.course}》已还原`, 'success')
            await refreshLibrary()
          } catch (err) { toast(err, 'error') }
        },
      }))
      actions.push(el('button', {
        className: 'btn-danger btn-sm',
        text: '永久删除',
        onClick: () => openConfirmModal(
          '永久删除课程确认',
          `将彻底删除《${item.course}》及其本地音频、PPT 关键帧、逐字稿与所有笔记历史版本，此操作不可撤销。确认永久删除？`,
          async () => {
            await api('library/trash-purge', {sessionId: item.session_id, confirmed: true})
            toast(`已永久删除《${item.course}》`, 'warning')
            await refreshLibrary()
          },
        ),
      }))
    }

    const starBtn = !isTrash ? el('button', {
      className: `icon-btn star-btn ${item.favorite ? 'starred' : ''}`,
      title: item.favorite ? '取消收藏' : '收藏',
      onClick: async () => {
        try {
          await api('library/metadata', {sessionId: item.session_id, favorite: !item.favorite})
          await refreshLibrary()
        } catch (err) { toast(err, 'error') }
      },
    }, [svgIcon('ic-star')]) : null

    container.append(el('div', {className: 'session-row'}, [
      el('div', {}, [
        el('div', {className: 'inline-gap'}, [
          starBtn,
          el('button', {
            className: 'session-title-link',
            text: item.course,
            onClick: () => !isTrash && openSessionInReader(item.session_id),
          }),
          el('span', {className: `badge ${stCls}`, text: stLabel}),
          item.missing_files ? el('span', {className: 'badge err', text: '文件缺失'}) : null,
        ]),
        el('div', {className: 'session-sub'}, metaParts.map(p => el('span', {text: p}))),
      ]),
      el('div', {className: 'tag-list'}, (item.tags || []).map(t => el('span', {className: 'tag-subtle', text: t}))),
      el('div', {className: 'inline-gap'}, actions),
    ]))
  }
}

async function runFullTextSearch() {
  const query = $('libSearchInput').value.trim()
  state.searchQuery = query
  $('libClearSearchBtn').hidden = !query
  if (!query) {
    $('libSearchResultsPanel').hidden = true
    return
  }
  const tags = $('libFilterTag').value.split(/[,，]/).map(s => s.trim()).filter(Boolean)
  try {
    const res = await api('library/search', {
      query,
      course: $('libFilterCourse').value.trim() || null,
      start: $('libFilterStart').value || null,
      end: $('libFilterEnd').value || null,
      tags: tags.length ? tags : null,
      fields: state.searchField ? [state.searchField] : null,
      includeDeleted: state.showingTrash,
    })
    const panel = $('libSearchResultsPanel')
    const box = $('libSearchResults')
    panel.hidden = false
    box.replaceChildren()
    $('libSearchSummary').textContent = `“${query}” 命中 ${res.total} 处结果`
    if (!res.hits.length) {
      box.append(el('p', {className: 'muted-empty', text: '没有找到匹配内容，可尝试调整关键词或放宽过滤条件。'}))
      return
    }
    for (const hit of res.hits) {
      const snippetEl = el('p', {className: 'hit-snippet'})
      appendHighlightedText(snippetEl, hit.snippet || '', query)
      box.append(el('div', {
        className: 'hit-card',
        onClick: () => openSessionInReader(hit.sessionId, {highlightTime: hit.timestamp, highlightField: hit.field}),
      }, [
        el('div', {className: 'inline-gap'}, [
          el('strong', {text: hit.course}),
          el('span', {className: 'badge accent', text: FIELD_LABELS[hit.field] || hit.field}),
          hit.timestamp != null ? el('span', {className: 'tag-subtle', text: formatDuration(hit.timestamp)}) : null,
          hit.teacher ? el('span', {className: 'hint-inline', text: hit.teacher}) : null,
          el('span', {className: 'hint-inline ml-auto', text: formatDateTime(hit.recordedAt)}),
        ]),
        snippetEl,
      ]))
    }
  } catch (err) { toast(err, 'error') }
}

function appendHighlightedText(parent, text, query) {
  if (!query) {
    parent.append(document.createTextNode(text))
    return
  }
  const lower = text.toLowerCase()
  const needle = query.toLowerCase()
  let pos = 0
  while (pos < text.length) {
    const idx = lower.indexOf(needle, pos)
    if (idx < 0) {
      parent.append(document.createTextNode(text.slice(pos)))
      break
    }
    if (idx > pos) parent.append(document.createTextNode(text.slice(pos, idx)))
    parent.append(el('mark', {text: text.slice(idx, idx + query.length)}))
    pos = idx + query.length
  }
}

// ------------------------------------------------------------------
// Immersive Note Reader (View 4)
// ------------------------------------------------------------------
async function openSessionData(sessionId) {
  const data = await api('library/session', {sessionId})
  state.currentSession = data
  return data
}

async function openSessionInReader(sessionId, options = {}) {
  try {
    await openSessionData(sessionId)
    navigate('reader')
    renderReader(options)
  } catch (err) { toast(err, 'error') }
}

async function openSessionInEditor(sessionId) {
  try {
    await openSessionData(sessionId)
    navigate('editor')
    renderEditor()
  } catch (err) { toast(err, 'error') }
}

function renderReader(options = {}) {
  const s = state.currentSession
  if (!s) {
    $('readerEmpty').hidden = false
    $('readerShell').hidden = true
    return
  }
  $('readerEmpty').hidden = true
  $('readerShell').hidden = false

  $('readerTitle').textContent = s.course
  $('readerFavBtn').classList.toggle('starred', Boolean(s.favorite))

  const meta = $('readerMeta')
  meta.replaceChildren()
  const bits = [
    formatDateTime(s.recorded_at),
    `时长 ${formatDuration(s.duration)}`,
    s.semester, s.teacher, s.week, s.section,
    s.note_version ? `版本 v${s.note_version}` : null,
  ].filter(Boolean)
  for (const b of bits) meta.append(el('span', {text: b}))
  for (const t of (s.tags || [])) meta.append(el('span', {className: 'tag-subtle', text: t}))

  const note = s.note
  $('readerGenerateBtn').querySelector('span').textContent = note?.report ? '重新生成笔记' : '生成笔记'

  // Conflict banner
  const cBar = $('readerConflictBar')
  if (s.conflict) {
    cBar.hidden = false
    cBar.replaceChildren(
      el('span', {text: '检测到待处理的手动编辑与 AI 生成版本冲突。'}),
      el('button', {
        className: 'btn-primary btn-sm',
        text: '对比并解决冲突',
        onClick: () => openConflictModal(s.session_id, s.conflict),
      }),
    )
  } else {
    cBar.hidden = true
  }

  // Intelligence bar (template, citations, usage/cost, retry failed chunks)
  const intel = note?.intelligence
  const iBar = $('readerIntelBar')
  if (intel) {
    iBar.hidden = false
    iBar.replaceChildren()
    const cv = intel.citation_validation
    const usage = intel.usage || {}
    const costStr = usage.cost != null
      ? `${usage.currency === 'CNY' ? '¥' : '$'}${usage.cost.toFixed(4)}${usage.cost_is_estimate ? ' (估算)' : ''}`
      : '费用未知（可在设置配置单价）'
    const left = el('div', {className: 'inline-gap'}, [
      el('span', {className: 'badge accent', text: `模板：${intel.template_id}`}),
      cv ? el('span', {
        className: `badge ${cv.valid ? 'ok' : 'warn'}`,
        text: cv.valid ? `来源校验通过 (${cv.citations?.length || 0} 条)` : `待核对 (${(cv.invalid_count || 0) + (cv.missing_count || 0) + (cv.unverified_quotes?.length || 0)} 处)`,
        title: cv.report || '',
      }) : null,
      el('span', {
        className: 'hint-inline',
        text: `Token ${usage.input_tokens || 0}↑ / ${usage.output_tokens || 0}↓ (${usage.usage_source || 'none'}) · ${costStr}`,
      }),
    ])
    const right = el('div', {className: 'inline-gap'})
    if (s.hasRetryableChunks) {
      right.append(el('button', {
        className: 'btn-primary btn-sm',
        text: '重试失败分段',
        onClick: async () => {
          try {
            toast('正在重试失败分段…')
            await api('generate-retry-chunks', {sessionId: s.session_id})
            toast('分段重试完成', 'success')
            await openSessionInReader(s.session_id)
          } catch (err) { toast(err, 'error') }
        },
      }))
    }
    iBar.append(left, right)
  } else {
    iBar.hidden = true
  }

  // Warning callout
  const warnBox = $('readerWarning')
  if (note?.warning) {
    warnBox.hidden = false
    warnBox.textContent = note.warning
  } else {
    warnBox.hidden = true
  }

  // Main prose
  const prose = $('readerProse')
  const toc = $('readerToc')
  toc.replaceChildren()
  if (note?.report) {
    renderMarkdownSafe(prose, note.report, {interactiveCitations: true})
    // Build TOC
    const headings = qsa('h1, h2, h3', prose)
    if (!headings.length) {
      toc.append(el('small', {className: 'hint-inline', text: '正文无多级标题'}))
    } else {
      headings.forEach((h, idx) => {
        const hid = `reader-h-${idx}`
        h.id = hid
        const lvl = Number(h.tagName.slice(1))
        toc.append(el('button', {
          className: `toc-link lvl-${lvl}`,
          text: h.textContent,
          onClick: () => h.scrollIntoView({behavior: 'smooth', block: 'start'}),
        }))
      })
    }
  } else {
    prose.replaceChildren(
      el('h2', {text: '尚未生成 AI 复习笔记'}),
      el('p', {
        text: s.transcriptAligned?.length
          ? '本节课已完成本地语音转写（见右侧逐字稿），点击右上角「生成笔记」即可整理为可追溯结构化笔记。'
          : '本节课已保留本地录音与板书截图。点击右上角「生成笔记」将先进行本机 CPU 中文转写，再整理为结构化笔记。',
      }),
    )
  }

  // Right Inspector: Transcript
  renderReaderTranscript(s, options.highlightTime)
  // Right Inspector: Slides
  renderReaderSlides(s)
  // Right Inspector: Emphasis
  renderReaderEmphasis(s)
  // Right Inspector: Reference
  $('readerReferenceBox').textContent = s.referenceText || '暂无课件补充文字。可在「编辑 · 版本 · 导出 → 课件/OCR 补充文本」中粘贴讲义内容。'

  if (options.highlightField === 'transcript' || options.highlightTime != null) {
    activateInspectorTab('transcript')
  } else if (options.highlightField === 'ocr') {
    activateInspectorTab('reference')
  }
}

function renderReaderTranscript(s, highlightTime = null) {
  const list = $('readerTranscriptList')
  list.replaceChildren()
  const filter = ($('transcriptFilterInput').value || '').trim().toLowerCase()
  const items = s.transcriptAligned || []
  if (!items.length) {
    list.append(el('p', {className: 'muted-empty', text: '暂无逐字稿（将在首次生成笔记时于本机 CPU 转写）。'}))
    return
  }
  let targetEl = null
  for (const seg of items) {
    if (filter && !seg.text.toLowerCase().includes(filter)) continue
    const rec = seg.recorded_time
    const orig = seg.original_video_time
    const isMatch = highlightTime != null && rec != null && Math.abs(rec - highlightTime) < 2.5
    const row = el('div', {
      className: `tr-line ${isMatch ? 'highlight' : ''}`,
      dataset: {sourceId: seg.id || '', recordedTime: rec != null ? String(rec) : ''},
    }, [
      el('div', {className: 'tr-stamps'}, [
        rec != null ? el('span', {text: `录制 ${formatDuration(rec)}`}) : null,
        orig != null && orig !== rec ? el('span', {className: 'tr-orig', text: `原视频 ${formatDuration(orig)}`}) : null,
      ]),
      el('div', {text: seg.text}),
    ])
    if (isMatch && !targetEl) targetEl = row
    list.append(row)
  }
  if (targetEl) targetEl.scrollIntoView({behavior: 'smooth', block: 'center'})
}

function renderReaderSlides(s) {
  const list = $('readerSlidesList')
  list.replaceChildren()
  const frames = s.note?.frames || []
  if (!frames.length) {
    list.append(el('p', {className: 'muted-empty', text: '暂无已整理的 PPT 关键帧（生成笔记后自动收录代表性清晰板书）。'}))
    return
  }
  frames.forEach((frame, idx) => {
    const recSec = (frame.timestampMs || 0) / 1000
    const origSec = frame.original_video_time
    const capText = `PPT 第 ${frame.page_number || idx + 1} 页 · 录制 ${formatDuration(recSec)}`
      + (origSec != null && Math.abs(origSec - recSec) > 0.5 ? ` · 原视频 ${formatDuration(origSec)}` : '')
    const src = 'data:image/jpeg;base64,' + frame.jpegBase64
    const card = el('div', {
      className: 'slide-card',
      dataset: {sourceId: frame.id || '', page: String(frame.page_number || idx + 1), recordedTime: String(recSec)},
      onClick: () => openLightbox(src, capText),
    }, [
      el('img', {src, alt: capText, loading: 'lazy'}),
      el('div', {className: 'slide-caption'}, [
        el('span', {text: `第 ${frame.page_number || idx + 1} 页`}),
        el('span', {text: origSec != null ? `原视频 ${formatDuration(origSec)}` : `录制 ${formatDuration(recSec)}`}),
      ]),
    ])
    list.append(card)
  })
}

function renderReaderEmphasis(s) {
  const list = $('readerEmphasisList')
  list.replaceChildren()
  const emph = s.note?.intelligence?.emphasis
  const findings = emph?.findings || []
  if (!findings.length) {
    list.append(el('p', {className: 'muted-empty', text: '暂无提取到的明确重点或排除项记录。'}))
    return
  }
  const groups = [
    ['explicit_emphasis', '老师明确强调', ''],
    ['explicit_exclusion', '老师明确排除 / 了解即可', 'exclude'],
    ['ai_inferred', 'AI 推测重点（打点附近，非老师原话）', 'inferred'],
    ['uncertain', '语气或否定待核对', 'uncertain'],
  ]
  for (const [kind, title, cls] of groups) {
    const rows = findings.filter(f => f.kind === kind)
    if (!rows.length) continue
    list.append(el('div', {className: 'emph-group-title', text: `${title} (${rows.length})`}))
    for (const f of rows) {
      list.append(el('div', {
        className: `emph-item ${cls}`,
        onClick: () => {
          activateInspectorTab('transcript')
          highlightTranscriptTarget(f.source_id, f.recorded_time)
        },
      }, [
        el('div', {className: 'emph-quote', text: f.quote}),
        el('div', {
          className: 'emph-meta',
          text: `${f.recorded_time != null ? formatDuration(f.recorded_time) + ' · ' : ''}${f.rationale || ''}`,
        }),
      ]))
    }
  }
}

function activateInspectorTab(name) {
  for (const b of qsa('#inspectorTabs .tab-btn')) b.classList.toggle('active', b.dataset.itab === name)
  for (const p of qsa('.inspector-pane')) p.classList.toggle('active', p.id === 'ipane-' + name)
}

function highlightTranscriptTarget(sourceId, recordedTime) {
  const lines = qsa('.tr-line', $('readerTranscriptList'))
  let best = null
  let bestDiff = Infinity
  for (const line of lines) {
    line.classList.remove('highlight')
    if (sourceId && line.dataset.sourceId === sourceId) {
      best = line
      break
    }
    if (recordedTime != null && line.dataset.recordedTime) {
      const diff = Math.abs(Number(line.dataset.recordedTime) - recordedTime)
      if (diff < bestDiff) {
        bestDiff = diff
        best = line
      }
    }
  }
  if (best) {
    best.classList.add('highlight')
    best.scrollIntoView({behavior: 'smooth', block: 'center'})
  }
}

function jumpToCitation(raw) {
  const inner = raw.slice(1, -1)
  const [left, sourceId = ''] = inner.split(/[·|]/).map(s => s.trim())
  if (left.startsWith('PPT')) {
    activateInspectorTab('slides')
    const pageMatch = left.match(/第\s*(\d+)\s*页/)
    const cards = qsa('.slide-card', $('readerSlidesList'))
    let target = null
    for (const c of cards) {
      c.classList.remove('highlight')
      if ((sourceId && c.dataset.sourceId === sourceId) || (pageMatch && c.dataset.page === pageMatch[1])) {
        target = c
      }
    }
    if (target) {
      target.classList.add('highlight')
      target.scrollIntoView({behavior: 'smooth', block: 'center'})
    }
    return
  }
  if (left.startsWith('课件') || left.startsWith('OCR')) {
    activateInspectorTab('reference')
    return
  }
  // Transcript / Bookmark -> parse clock mm:ss or h:mm:ss
  activateInspectorTab('transcript')
  const clockMatch = left.match(/(?:(\d+):)?(\d{1,3}):(\d{2})/)
  let sec = null
  if (clockMatch) {
    sec = (Number(clockMatch[1] || 0) * 3600) + Number(clockMatch[2]) * 60 + Number(clockMatch[3])
  }
  highlightTranscriptTarget(sourceId, sec)
}

function openLightbox(src, caption) {
  $('lightboxImg').src = src
  $('lightboxCaption').textContent = caption
  $('modalLightbox').showModal()
}

// ------------------------------------------------------------------
// Editor, Versions & Multi-Format Export (View 5)
// ------------------------------------------------------------------
let previewTimer = null
function renderEditor() {
  const s = state.currentSession
  if (!s) {
    $('editorEmpty').hidden = false
    $('editorShell').hidden = true
    return
  }
  $('editorEmpty').hidden = true
  $('editorShell').hidden = false
  $('editorCourseTitle').textContent = s.course
  $('editorVersionBadge').textContent = `v${s.note_version || 0}`
  const mdText = s.note?.report || ''
  state.editorOriginal = mdText
  state.editorDirty = false
  $('editorTextarea').value = mdText
  $('editorCharCount').textContent = `${mdText.length} 字`
  $('editorDirtyLabel').textContent = '已同步'
  renderMarkdownSafe($('editorPreview'), mdText)

  $('referenceTextarea').value = s.referenceText || ''
  renderVersionsList(s.versions || [])
  $('editorVerCount').textContent = String((s.versions || []).length)
  $('versionPreviewTitle').textContent = '选择左侧版本查看内容'
  $('versionRestoreBtn').hidden = true
  $('versionPreviewBody').replaceChildren(el('p', {className: 'muted-empty', text: '点击任意历史版本预览其正文。'}))
}

function scheduleEditorPreview() {
  clearTimeout(previewTimer)
  const val = $('editorTextarea').value
  state.editorDirty = val !== state.editorOriginal
  $('editorDirtyLabel').textContent = state.editorDirty ? '未保存更改' : '已同步'
  $('editorCharCount').textContent = `${val.length} 字`
  previewTimer = setTimeout(() => renderMarkdownSafe($('editorPreview'), val), 160)
}

async function saveEditorNote() {
  const s = state.currentSession
  if (!s) return
  const markdown = $('editorTextarea').value
  try {
    const res = await api('library/note-save', {
      sessionId: s.session_id,
      markdown,
      expectedRevision: s.note_revision,
    }, {allowConflict: true})
    if (res.conflict) {
      const latest = await openSessionData(s.session_id)
      openConflictModal(s.session_id, {
        expectedRevision: s.note_revision,
        currentRevision: latest.note_revision,
        currentMarkdown: latest.note?.report || '',
        generatedMarkdown: markdown,
        manualSaveConflict: true,
      })
      return
    }
    state.editorOriginal = res.markdown
    state.editorDirty = false
    $('editorDirtyLabel').textContent = `已保存 · v${res.version}`
    $('editorVersionBadge').textContent = `v${res.version}`
    toast('笔记已保存并记录新版本', 'success')
    await openSessionData(s.session_id)
    renderVersionsList(state.currentSession.versions || [])
    $('editorVerCount').textContent = String((state.currentSession.versions || []).length)
    await refreshLibrary()
  } catch (err) { toast(err, 'error') }
}

function renderVersionsList(versions) {
  const box = $('versionList')
  box.replaceChildren()
  if (!versions.length) {
    box.append(el('p', {className: 'muted-empty', text: '暂无历史版本。'}))
    return
  }
  const sourceLabels = {
    generated: 'AI 生成',
    edit: '手动编辑',
    'pre-edit': '编辑前快照',
    'before-generation': '生成前快照',
    scan: '扫描导入',
  }
  for (const v of versions) {
    const srcLabel = v.source.startsWith('restore:') ? `恢复自 v${v.source.slice(8)}` : (sourceLabels[v.source] || v.source)
    box.append(el('button', {
      className: `version-item ${state.selectedVersion === v.version ? 'selected' : ''}`,
      onClick: () => loadVersionPreview(v.version),
    }, [
      el('div', {className: 'inline-gap'}, [
        el('strong', {text: `版本 v${v.version}`}),
        el('span', {className: 'tag-subtle', text: srcLabel}),
        el('span', {className: 'hint-inline ml-auto', text: `${v.characters} 字`}),
      ]),
      el('small', {className: 'hint-inline', text: formatDateTime(v.created_at)}),
    ]))
  }
}

async function loadVersionPreview(version) {
  const s = state.currentSession
  if (!s) return
  try {
    const data = await api('library/version', {sessionId: s.session_id, version})
    state.selectedVersion = version
    renderVersionsList(s.versions || [])
    $('versionPreviewTitle').textContent = `版本 v${data.version} · ${formatDateTime(data.created_at)}`
    $('versionRestoreBtn').hidden = false
    renderMarkdownSafe($('versionPreviewBody'), data.content || '')
  } catch (err) { toast(err, 'error') }
}

async function runBackendExport(format, extra = {}) {
  const s = state.currentSession
  if (!s) return
  toast('正在本地生成导出文件…')
  try {
    const res = await api('library/export', {format, sessionId: s.session_id, course: s.course, ...extra})
    state.exportHistory.unshift({...res, createdAt: new Date().toLocaleTimeString()})
    state.exportHistory = state.exportHistory.slice(0, 10)
    renderExportHistory()
    if (res.downloadUrl) triggerDownload(res.downloadUrl, res.fileName)
    toast(`导出完成：${res.fileName}`, 'success')
  } catch (err) { toast(err, 'error') }
}

function renderExportHistory() {
  const panel = $('exportHistoryPanel')
  const list = $('exportHistoryList')
  if (!state.exportHistory.length) {
    panel.hidden = true
    return
  }
  panel.hidden = false
  list.replaceChildren()
  for (const item of state.exportHistory) {
    list.append(el('div', {className: 'export-result-row'}, [
      el('span', {text: `${item.createdAt} · ${item.fileName}`}),
      item.downloadUrl
        ? el('button', {
            className: 'btn-secondary btn-sm',
            text: '再次下载',
            onClick: () => triggerDownload(item.downloadUrl, item.fileName),
          })
        : el('span', {className: 'hint-inline', text: '已写入 data/exports/'}),
    ]))
  }
}

async function exportStandaloneHtml() {
  const s = state.currentSession
  if (!s) return
  try {
    const mathCss = await fetch('/math.css').then(r => { if (!r.ok) throw new Error('无法读取公式样式'); return r.text() })
    const temp = document.createElement('div')
    renderMarkdownSafe(temp, s.note?.report || '')
    const framesHtml = (s.note?.frames || []).map((f, i) => {
      const cap = `PPT 第 ${f.page_number || i + 1} 页 · ${formatDuration((f.timestampMs || 0) / 1000)}`
      return `<figure><img src="data:image/jpeg;base64,${f.jpegBase64}" alt="${escapeHtmlAttr(cap)}"><figcaption>${escapeHtmlAttr(cap)}</figcaption></figure>`
    }).join('')
    const trHtml = (s.transcriptAligned || []).map(item => {
      const st = item.recorded_time != null ? `[${formatDuration(item.recorded_time)}] ` : ''
      return `<p>${escapeHtmlAttr(st + item.text)}</p>`
    }).join('')
    const safeTitle = escapeHtmlAttr(s.course)
    const html = `<!doctype html><html lang="zh-CN"><meta charset="utf-8">`
      + `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; font-src data:; img-src data:">`
      + `<meta name="viewport" content="width=device-width,initial-scale=1"><title>${safeTitle}</title>`
      + `<style>${mathCss}\nbody{font:15px/1.8 system-ui,"Microsoft YaHei",sans-serif;max-width:860px;margin:0 auto;padding:28px;background:#faf9f6;color:#1d2220}figure{margin:18px 0;text-align:center}figure img{max-width:100%;border-radius:8px}figcaption{color:#58635f;font-size:13px}pre,blockquote{background:#f3f2ee;padding:12px;border-radius:8px}table{border-collapse:collapse;width:100%}th,td{border:1px solid #d4d0c7;padding:6px}</style>`
      + `<main><h1>${safeTitle}</h1><article>${temp.innerHTML}</article>${framesHtml ? '<h2>PPT 关键帧</h2>' + framesHtml : ''}${trHtml ? '<h2>课堂逐字稿</h2>' + trHtml : ''}</main></html>`
    const blobUrl = URL.createObjectURL(new Blob([html], {type: 'text/html'}))
    triggerDownload(blobUrl, `${s.course.replace(/[\\/:*?"<>|]/g, '_')}.html`)
    setTimeout(() => URL.revokeObjectURL(blobUrl), 30000)
    toast('离线 HTML 已生成并下载', 'success')
  } catch (err) { toast(err, 'error') }
}

function escapeHtmlAttr(str) {
  return String(str || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
}

// ------------------------------------------------------------------
// Settings Center, Templates, Prices, Models, Storage & Diagnostics (View 7)
// ------------------------------------------------------------------
function renderSettingsView() {
  if (!state.config) return
  renderDpapiBanner()
  $('setBaseUrl').value = state.config.baseURL || ''
  $('setProviderPreset').value = Object.values(PROVIDER_TEMPLATES).includes(state.config.baseURL) ? state.config.baseURL : ''
  $('setApiKey').value = ''
  $('setApiKey').placeholder = state.config.hasKey ? '已安全保护 · 同地址留空保留' : '请输入 API Key（本地无鉴权服务可留空）'
  $('setClearKey').checked = false
  $('setModel').value = state.config.model || ''
  $('setVision').checked = Boolean(state.config.vision)
  $('setNoteTemplate').value = state.config.noteTemplate || 'standard'
  $('setChunkStrategy').value = state.config.chunkStrategy || 'hybrid'
  $('setNoteRequirements').value = state.config.noteRequirements || ''

  $('prefNotifications').checked = Boolean(state.preferences.notificationsEnabled)
  $('prefTheme').value = state.preferences.theme || 'system'

  renderTemplatesManager()
  renderPriceTable()
  if (state.modelStatus) renderLocalModels(state.modelStatus)
  if (state.status?.storage) renderStorageStats(state.status.storage)
}

function renderDpapiBanner() {
  const ks = state.keyStatus || {}
  const banner = $('dpapiStatusBanner')
  banner.replaceChildren()
  if (ks.needsMigration && !ks.protected) {
    banner.className = 'security-banner warn'
    banner.append(
      el('div', {}, [
        el('strong', {text: '发现旧版明文 API Key 配置'}),
        el('div', {className: 'hint-inline', text: '点击右侧按钮原子迁移至 Windows 当前用户 DPAPI 加密保护并移除明文字段。'}),
      ]),
      el('button', {
        type: 'button',
        className: 'btn-primary btn-sm',
        text: '立即迁移到 DPAPI 保护',
        onClick: async () => {
          try {
            const res = await api('key-migrate')
            state.keyStatus = res.keyStatus
            await reloadInit()
            toast(res.message || '迁移完成', 'success')
            renderSettingsView()
          } catch (err) { toast(err, 'error') }
        },
      }),
    )
  } else if (ks.endpointMatches === false) {
    banner.className = 'security-banner warn'
    banner.append(el('span', {text: ks.reason || 'API 地址已变化，为保护安全未复用旧密钥，请输入新地址对应的 API Key 后保存。'}))
  } else if (ks.protected && ks.hasKey) {
    banner.className = 'security-banner ok'
    banner.append(el('span', {text: '✓ 当前 API Key 已由 Windows DPAPI（当前用户作用域）加密保护，且严格绑定至当前 Base URL。'}))
  } else {
    banner.className = 'security-banner'
    banner.append(el('span', {text: '尚未保存加密 API Key。输入密钥并保存后将自动启用 Windows DPAPI 保护。'}))
  }
}

function renderTemplatesManager() {
  const list = $('templateList')
  list.replaceChildren()
  for (const tpl of state.templates) {
    const actions = tpl.builtin
      ? [el('span', {className: 'tag-subtle', text: '内置模板'})]
      : [
          el('button', {
            type: 'button',
            className: 'btn-ghost btn-sm',
            text: '编辑',
            onClick: () => openTemplateForm(tpl),
          }),
          el('button', {
            type: 'button',
            className: 'btn-danger-ghost btn-sm',
            text: '删除',
            onClick: async () => {
              try {
                const res = await api('template-delete', {id: tpl.id})
                state.templates = res.templates
                populateTemplateSelects()
                renderTemplatesManager()
                toast(`已删除模板「${tpl.name}」`)
              } catch (err) { toast(err, 'error') }
            },
          }),
        ]
    list.append(el('div', {className: 'tpl-card'}, [
      el('div', {className: 'inline-gap'}, [
        el('strong', {text: tpl.name}),
        el('span', {className: 'hint-inline ml-auto', text: tpl.id}),
      ]),
      el('p', {className: 'panel-desc', text: tpl.description || '自定义笔记整理模板'}),
      el('div', {className: 'tag-list'}, (tpl.required_sections || []).slice(0, 5).map(sec => el('span', {className: 'tag-subtle', text: sec}))),
      el('div', {className: 'inline-gap mt-6'}, actions),
    ]))
  }
}

function openTemplateForm(tpl = null) {
  const form = $('templateEditorForm')
  form.hidden = false
  $('tplFormTitle').textContent = tpl ? `编辑自定义模板 · ${tpl.id}` : '新建自定义模板'
  $('tplId').value = tpl?.id || ''
  $('tplId').readOnly = Boolean(tpl)
  $('tplName').value = tpl?.name || ''
  $('tplDesc').value = tpl?.description || ''
  $('tplSections').value = (tpl?.required_sections || []).join('、')
  $('tplInstructions').value = tpl?.instructions || ''
  $('tplName').focus()
}

function renderPriceTable() {
  const box = $('priceTableBody')
  box.replaceChildren()
  const prices = state.config?.notePrices || {}
  const entries = Object.entries(prices)
  if (!entries.length) {
    box.append(el('p', {className: 'muted-empty', text: '暂未配置模型单价。配置后可在阅读器与任务中心自动核算单课费用。'}))
    return
  }
  for (const [modelName, p] of entries) {
    const sym = p.currency === 'CNY' ? '¥' : '$'
    box.append(el('div', {className: 'price-row'}, [
      el('strong', {text: modelName}),
      el('span', {className: 'hint-inline', text: `输入 ${sym}${p.input_per_million}/M · 输出 ${sym}${p.output_per_million}/M (${p.currency})`}),
      el('button', {
        type: 'button',
        className: 'btn-ghost btn-sm',
        text: '移除',
        onClick: async () => {
          const next = {...prices}
          delete next[modelName]
          await saveNotePrices(next)
        },
      }),
    ]))
  }
}

async function saveNotePrices(nextPrices) {
  try {
    const res = await api('settings', {...state.config, apiKey: '', notePrices: nextPrices})
    applyInitPayload(res)
    renderPriceTable()
    toast('模型价格配置已保存', 'success')
  } catch (err) { toast(err, 'error') }
}

function renderLocalModels(statusPayload) {
  state.modelStatus = statusPayload
  const cat = statusPayload?.catalog
  const dl = statusPayload?.download
  const list = $('modelFilesList')
  list.replaceChildren()
  if (cat) {
    const statusMap = {ready: ['已就绪', 'ok'], partial: ['断点待续传', 'warn'], mismatch: ['校验不匹配', 'err'], missing: ['未下载', 'warn']}
    for (const f of cat.files || []) {
      const [lbl, cls] = statusMap[f.status] || [f.status, '']
      list.append(el('div', {className: 'model-file-row'}, [
        el('div', {}, [
          el('strong', {text: f.name}),
          el('div', {
            className: 'hint-inline',
            text: `期望 ${formatBytes(f.expectedSize)} · 当前 ${formatBytes(f.exists ? f.size : f.partialBytes)}`
              + (f.hashVerified ? ' · SHA-256 已核验' : ''),
          }),
        ]),
        el('span', {className: `badge ${cls}`, text: lbl}),
      ]))
    }
    const overallMap = {ready: '本地语音已就绪', partial: '语音模型断点续传', mismatch: '语音模型校验失败', missing: '语音模型待下载'}
    $('metricReadiness').textContent = overallMap[cat.status] || '检测中'
    $('metricReadinessSub').textContent = (state.keyStatus?.protected ? 'DPAPI 密钥保护' : '密钥未加密/未配置')
  }
  if (dl) renderModelDownloadState(dl)
}

function renderModelDownloadState(dl) {
  const active = Boolean(dl.active)
  const paused = dl.status === 'paused'
  $('dlStartBtn').hidden = active
  $('dlPauseBtn').hidden = !active || paused
  $('dlResumeBtn').hidden = !active || !paused
  $('dlCancelBtn').hidden = !active
  $('dlProgressTrack').hidden = !active && dl.status !== 'completed'
  $('dlProgressFill').style.width = `${dl.percent || 0}%`
  let text = dl.message || ''
  if (active && dl.speedBps > 0) {
    text += ` · ${formatBytes(dl.speedBps)}/s`
    if (dl.etaSeconds != null) text += ` · 剩余约 ${Math.ceil(dl.etaSeconds)} 秒`
  }
  $('dlStatusText').textContent = text
  if ($('onbModelHint')) $('onbModelHint').textContent = text
}

function renderStorageStats(storage) {
  const grid = $('storageStatsGrid')
  grid.replaceChildren()
  const cats = storage.categories || {}
  const cells = [
    ['磁盘可用空间', formatBytes(storage.freeBytes)],
    ['课程录音 (WAV)', formatBytes(cats.audio || 0)],
    ['PPT 关键帧 (JPG)', formatBytes(cats.screenshots || 0)],
    ['本地模型缓存', formatBytes(cats.models || 0)],
    ['临时下载缓存', formatBytes(cats.temporary || 0)],
    ['当前写入速率', `${formatBytes(storage.writeBytesPerSecond || 0)}/s`],
  ]
  for (const [label, val] of cells) {
    grid.append(el('div', {className: 'storage-cell'}, [
      el('span', {text: label}),
      el('strong', {text: val}),
    ]))
  }
}

function renderDiagnostics(report, targetId = 'diagnosticsResult') {
  const box = $(targetId)
  box.replaceChildren()
  const overallMap = {PASS: ['全部通过', 'ok'], WARNING: ['有提醒项', 'warn'], ERROR: ['发现问题', 'err']}
  const [lbl, cls] = overallMap[report.overall] || [report.overall, '']
  box.append(el('div', {className: 'inline-bar mb-8'}, [
    el('span', {className: `badge ${cls}`, text: `总体结论：${lbl}`}),
    el('span', {className: 'hint-inline', text: `版本 ${report.app_version} · 模式 ${report.mode} · Python ${report.python?.version || '--'}`}),
  ]))
  for (const f of report.findings || []) {
    box.append(el('div', {className: 'diag-row'}, [
      el('div', {className: 'diag-row-main'}, [
        el('strong', {text: f.summary}),
        f.recommendation ? el('small', {className: 'diag-rec', text: `建议：${f.recommendation}`}) : null,
      ]),
      el('span', {className: `badge ${f.status}`, text: f.status}),
    ]))
  }
}

function renderNotificationPopover() {
  const list = $('notifList')
  list.replaceChildren()
  if (!state.notifications.length) {
    list.append(el('p', {className: 'muted-empty', text: '暂无通知'}))
    return
  }
  for (const n of state.notifications.slice(0, 20)) {
    list.append(el('div', {className: 'notif-item'}, [
      el('strong', {text: n.title}),
      el('p', {text: n.message}),
    ]))
  }
}

// ------------------------------------------------------------------
// Modals: Generate, Metadata, Conflict, Onboarding, Confirm
// ------------------------------------------------------------------
function openGenerateModal(session) {
  state.genTarget = {course: session.course, sessionId: session.session_id, revision: session.note_revision}
  $('genModalCourseInfo').textContent = `课程：《${session.course}》 · 时长 ${formatDuration(session.duration)}`
  $('genTemplate').value = state.config.noteTemplate || 'standard'
  $('genStrategy').value = state.config.chunkStrategy || 'hybrid'
  $('genRequirements').value = state.config.noteRequirements || ''
  $('genForceRefresh').checked = false
  const scope = state.config.vision ? '逐字稿、打点、课件文字及最多 8 张压缩 PPT 关键帧' : '逐字稿、打点及课件文字（音频与图片留在本机）'
  $('genPrivacyBox').textContent = `将把${scope}发送至 ${state.config.baseURL}（模型：${state.config.model}），可能产生对话费用。若生成期间您手动编辑了笔记，系统将触发冲突对比，不会静默覆盖手改稿。`
  $('modalGenerate').showModal()
}

function openMetadataModal(item) {
  state.metaTargetSid = item.session_id
  $('metaSemester').value = item.semester || ''
  $('metaTeacher').value = item.teacher || ''
  $('metaWeek').value = item.week || ''
  $('metaSection').value = item.section || ''
  $('metaTags').value = (item.tags || []).join(', ')
  $('metaFavorite').checked = Boolean(item.favorite)
  $('modalMetadata').showModal()
}

function openConflictModal(sessionId, conflict) {
  state.pendingConflict = {sessionId, ...conflict}
  $('conflictCurrentText').value = conflict.currentMarkdown || ''
  $('conflictGeneratedText').value = conflict.generatedMarkdown || ''
  $('modalConflict').showModal()
}

function openConfirmModal(title, message, onConfirm) {
  $('confirmTitle').textContent = title
  $('confirmMessage').textContent = message
  state.confirmAction = onConfirm
  $('modalConfirm').showModal()
}

function openOnboarding(step = 1) {
  state.onbStep = step
  syncOnboardingStep()
  $('onbBaseUrl').value = state.config?.baseURL || ''
  $('onbPreset').value = Object.values(PROVIDER_TEMPLATES).includes(state.config?.baseURL) ? state.config.baseURL : ''
  $('onbModel').value = state.config?.model || ''
  $('onbApiKey').value = ''
  $('onbApiMsg').textContent = state.config?.hasKey ? '当前已配置有效密钥，可直接跳过或更新' : ''
  const cat = state.modelStatus?.catalog
  $('onbModelStatus').textContent = cat
    ? `当前状态：${cat.status === 'ready' ? '已就绪（SHA-256 校验通过）' : cat.status === 'partial' ? '已有断点可续传' : '尚未下载'} · 已就绪 ${formatBytes(cat.totalPresentBytes)} / ${formatBytes(cat.totalExpectedBytes)}`
    : '正在读取模型状态…'
  $('modalOnboarding').showModal()
}

function syncOnboardingStep() {
  for (const elStep of qsa('#onbStepper .step')) {
    const n = Number(elStep.dataset.step)
    elStep.classList.toggle('active', n === state.onbStep)
    elStep.classList.toggle('done', n < state.onbStep)
  }
  for (const pane of qsa('.onb-pane')) {
    pane.classList.toggle('active', Number(pane.dataset.step) === state.onbStep)
  }
  $('onbPrevBtn').hidden = state.onbStep <= 1
  $('onbNextBtn').textContent = state.onbStep >= 4 ? '完成并进入工作台' : '下一步'
}

// ------------------------------------------------------------------
// Init & Event Wiring
// ------------------------------------------------------------------
function populateTemplateSelects() {
  for (const selId of ['setNoteTemplate', 'genTemplate']) {
    const sel = $(selId)
    const prev = sel.value
    sel.replaceChildren()
    for (const tpl of state.templates) sel.add(new Option(`${tpl.name} (${tpl.id})`, tpl.id))
    if (prev) sel.value = prev
  }
}

function applyInitPayload(data) {
  state.appVersion = data.appVersion || ''
  state.config = data.settings
  state.keyStatus = data.keyStatus || data.settings?.keyStatus
  state.presets = data.presets || {}
  state.templates = data.templates || []
  if (data.preferences) state.preferences = {...state.preferences, ...data.preferences}
  if (data.modelStatus) renderLocalModels(data.modelStatus)

  applyTheme(state.preferences.theme || 'system')
  populateTemplateSelects()
  updateTopSecurityIndicators()
  updatePrivacyHints()
  syncActionButtons()
}

async function reloadInit() {
  const data = await api('init')
  applyInitPayload(data)
  return data
}

function activateComposerTab(name) {
  for (const b of qsa('#taskComposerTabs .tab-btn')) b.classList.toggle('active', b.dataset.subtab === name)
  for (const p of qsa('#view-tasks .subpanel')) p.classList.toggle('active', p.id === 'subtab-' + name)
}

async function pollNow() {
  const s = await api('status', {notificationCursor: state.notifCursor})
  renderStatus(s)
}

async function pollLoop() {
  try {
    await pollNow()
    state.pollTick++
    if (!state.importing && state.pollTick % 2 === 1) {
      const tabs = await api('browser-tabs')
      renderTabs(tabs)
    }
  } catch (err) {
    if (err instanceof TypeError) toast('本地服务已断开，请检查启动窗口', 'error')
  }
  setTimeout(pollLoop, 1000)
}

function bindEvents() {
  // Navigation & mobile sidebar
  for (const btn of qsa('#mainNav .nav-item')) {
    btn.addEventListener('click', () => navigate(btn.dataset.view))
  }
  $('openSidebar').addEventListener('click', () => $('appShell').classList.add('sidebar-open'))
  $('closeSidebar').addEventListener('click', () => $('appShell').classList.remove('sidebar-open'))
  $('sidebarBackdrop').addEventListener('click', () => $('appShell').classList.remove('sidebar-open'))
  $('topLivePill').addEventListener('click', () => navigate('tasks'))
  $('topKeyPill').addEventListener('click', () => { navigate('settings'); activateSettingsTab('api') })
  $('openOnboardingBtn').addEventListener('click', () => openOnboarding(1))
  $('themeToggleBtn').addEventListener('click', async () => {
    const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'
    try {
      const res = await api('preferences', {theme: next})
      state.preferences = res.preferences
      applyTheme(next)
    } catch (err) { toast(err, 'error') }
  })

  // Notification popover
  $('notifBellBtn').addEventListener('click', e => {
    e.stopPropagation()
    const pop = $('notifPopover')
    pop.hidden = !pop.hidden
    if (!pop.hidden) $('bellDot').hidden = true
  })
  $('clearNotifBtn').addEventListener('click', () => {
    state.notifications = []
    renderNotificationPopover()
  })
  document.addEventListener('click', e => {
    if (!$('notifPopover').hidden && !e.target.closest('.notif-wrap')) $('notifPopover').hidden = true
  })

  // Global Search (Ctrl+K)
  $('globalSearchInput').addEventListener('keydown', e => {
    if (e.key === 'Enter') {
      $('libSearchInput').value = $('globalSearchInput').value
      navigate('library')
      runFullTextSearch()
    }
  })
  document.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault()
      $('globalSearchInput').focus()
      $('globalSearchInput').select()
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's' && state.view === 'editor' && state.currentSession) {
      e.preventDefault()
      saveEditorNote()
    }
    if (e.key === 'F9' && !e.repeat && state.status && !state.status.globalF9) {
      if (state.status.recording) {
        e.preventDefault()
        api('bookmark').then(() => toast('已打点', 'success')).catch(err => toast(err, 'error'))
      } else if (state.status.isolatedTasks?.length) {
        e.preventDefault()
        const t = state.status.isolatedTasks[0]
        api('task-bookmark', {taskId: t.taskId}).then(() => toast(`已为《${t.course}》打点`, 'success')).catch(err => toast(err, 'error'))
      }
    }
  })

  // Close modals
  for (const btn of qsa('[data-close-modal]')) {
    btn.addEventListener('click', () => $(btn.dataset.closeModal).close())
  }

  // Dashboard shortcuts & quick recording
  $('dashGoTasks').addEventListener('click', () => navigate('tasks'))
  $('dashViewAllLib').addEventListener('click', () => navigate('library'))
  $('dashOpenScreenMode').addEventListener('click', () => { navigate('tasks'); activateComposerTab('screen') })
  for (const id of ['dashCourse', 'taskCourse']) {
    $(id).addEventListener('input', e => {
      state.userEditedCourse = Boolean(e.target.value.trim())
      const other = id === 'dashCourse' ? 'taskCourse' : 'dashCourse'
      $(other).value = e.target.value
    })
  }
  for (const id of ['dashAutoGen', 'taskAutoGen']) {
    $(id).addEventListener('change', e => {
      const other = id === 'dashAutoGen' ? 'taskAutoGen' : 'dashAutoGen'
      $(other).checked = e.target.checked
      updatePrivacyHints()
    })
  }
  for (const id of ['dashBrowserTab', 'taskBrowserTab']) {
    $(id).addEventListener('change', e => {
      state.selectedTab = e.target.value
      const other = id === 'dashBrowserTab' ? 'taskBrowserTab' : 'dashBrowserTab'
      $(other).value = state.selectedTab
      syncCourseNameFromTab(state.selectedTab)
      syncActionButtons()
    })
  }

  const openBrowserFn = async () => {
    try {
      const res = await api('browser-open')
      state.selectedTab = ''
      renderTabs(res)
      toast('专用浏览器已打开，请在窗口中登录并打开录播课')
    } catch (err) { toast(err, 'error') }
  }
  $('dashBrowserOpen').addEventListener('click', openBrowserFn)
  $('taskBrowserOpen').addEventListener('click', openBrowserFn)
  $('taskRefreshTabs').addEventListener('click', async () => {
    try {
      renderTabs(await api('browser-tabs'))
      toast('已刷新标签页列表')
    } catch (err) { toast(err, 'error') }
  })

  $('dashBrowserStart').addEventListener('click', async () => {
    try {
      if (state.status?.recording) {
        await api('stop')
        toast('已停止录制', 'success')
        await pollNow()
        await refreshLibrary()
        return
      }
      const tabId = $('dashBrowserTab').value
      if (!tabId) throw new Error('请先打开云课堂并点开录播课')
      const course = $('dashCourse').value.trim() || state.tabMap.get(tabId)?.title?.slice(0, 60) || '课堂实录'
      $('dashCourse').value = $('taskCourse').value = course
      const autoGenerate = $('dashAutoGen').checked
      await api('browser-start', {
        course, preset: $('dashPreset').value, tabId,
        speed: Number($('dashSpeed').value), autoGenerate, isolated: false,
        ...destinationPayload(),
      })
      toast('后台挂课已启动，请勿最小化课程窗口', 'success')
      await pollNow()
    } catch (err) { toast(err, 'error') }
  })

  // Dashboard MP4 / Link import
  $('dashLocalMp4Btn').addEventListener('click', () => {
    if (!$('dashCourse').value.trim()) return toast('请先填写课程名称', 'warning')
    $('dashFileInput').click()
  })
  $('dashFileInput').addEventListener('change', () => {
    const f = $('dashFileInput').files[0]
    $('dashFileInput').value = ''
    if (f) doImportVideo($('dashCourse').value, $('dashPreset').value, f, null)
  })
  $('dashLinkBtn').addEventListener('click', () => {
    const url = $('dashLinkUrl').value
    $('dashLinkUrl').value = ''
    doImportVideo($('dashCourse').value, $('dashPreset').value, null, url)
  })

  // Task Center composer tabs & experimental mode
  for (const btn of qsa('#taskComposerTabs .tab-btn')) {
    btn.addEventListener('click', () => activateComposerTab(btn.dataset.subtab))
  }
  $('toggleExperimentalMulti').addEventListener('change', async e => {
    try {
      const res = await api('preferences', {experimentalMultiCourse: e.target.checked})
      state.preferences = res.preferences
      syncActionButtons()
      toast(e.target.checked ? '已开启实验性多课独立音轨模式（最多 3 路，严格隔离不混音）' : '已切回单课稳定模式 (WASAPI)')
    } catch (err) {
      e.target.checked = !e.target.checked
      toast(err, 'error')
    }
  })

  $('taskProbeBtn').addEventListener('click', async () => {
    const tabId = $('taskBrowserTab').value
    if (!tabId) return
    const box = $('taskProbeResult')
    box.hidden = false
    box.textContent = '正在探测课程播放器…'
    try {
      const info = await api('browser-probe', {tabId})
      if (!info.hasVideo) {
        box.textContent = '未在该标签页检测到 <video> 播放器，请确认课程视频已加载。'
      } else {
        box.textContent = `检测到播放器：进度 ${formatDuration(info.currentTime || 0)} / ${formatDuration(info.duration || 0)} · `
          + `倍速 ${info.rate || 1}× · ${info.paused ? '已暂停' : '播放中'}${info.muted ? ' · 静音' : ''} · `
          + `独立音轨 API (captureStream)：${info.supported ? '支持（可尝试实验性独立采集）' : '不支持（请使用单课模式）'}`
      }
    } catch (err) {
      box.textContent = err.message
    }
  })

  $('taskBrowserStart').addEventListener('click', async () => {
    try {
      const multiMode = Boolean(state.preferences.experimentalMultiCourse)
      if (!multiMode && state.status?.recording) {
        await api('stop')
        toast('已停止录制', 'success')
        await pollNow()
        await refreshLibrary()
        return
      }
      const tabId = $('taskBrowserTab').value
      if (!tabId) throw new Error('请先选择录播课标签页')
      const course = $('taskCourse').value.trim() || state.tabMap.get(tabId)?.title?.slice(0, 60) || '课堂实录'
      await api('browser-start', {
        course,
        preset: $('taskPreset').value,
        tabId,
        speed: Number($('taskSpeed').value),
        autoGenerate: $('taskAutoGen').checked,
        isolated: multiMode,
        ...destinationPayload(),
      })
      toast(multiMode ? `已添加独立音轨任务《${course}》` : `已启动单课后台挂课《${course}》`, 'success')
      await pollNow()
    } catch (err) { toast(err, 'error') }
  })

  // Screen capture controls
  $('refreshWinBtn').addEventListener('click', () => refreshWindows().then(() => toast('已刷新桌面窗口')).catch(err => toast(err, 'error')))
  $('windowPick').addEventListener('change', () => {
    const w = state.windowMap.get($('windowPick').value)
    if (!w) return
    state.region = w.rect
    $('screenRegionLabel').textContent = `窗口选区：${w.rect[2]} × ${w.rect[3]}`
    if (!$('screenCourse').value.trim()) $('screenCourse').value = w.title.replace(/[\\/]/g, ' · ').slice(0, 60)
    syncActionButtons()
  })
  $('pickRegionBtn').addEventListener('click', async () => {
    try {
      const box = await api('select')
      if (!box) return
      if (Math.min(box[2], box[3]) < 32) throw new Error('选区过小，请重新框选')
      state.region = box
      $('windowPick').value = ''
      $('screenRegionLabel').textContent = `自由框选：${box[2]} × ${box[3]} (${box[0]}, ${box[1]})`
      syncActionButtons()
    } catch (err) { toast(err, 'error') }
  })
  $('startScreenBtn').addEventListener('click', async () => {
    try {
      const course = $('screenCourse').value.trim()
      if (!course) throw new Error('请填写课程名称')
      await api('start', {course, preset: $('screenPreset').value, region: state.region})
      toast(`已开始单课录屏《${course}》`, 'success')
      await pollNow()
    } catch (err) { toast(err, 'error') }
  })

  // Task Center import
  $('taskLocalMp4Btn').addEventListener('click', () => {
    if (!$('importCourse').value.trim()) return toast('请先填写课程名称', 'warning')
    $('taskFileInput').click()
  })
  $('taskFileInput').addEventListener('change', () => {
    const f = $('taskFileInput').files[0]
    $('taskFileInput').value = ''
    if (f) doImportVideo($('importCourse').value, $('importPreset').value, f, null)
  })
  $('taskLinkBtn').addEventListener('click', () => {
    const url = $('taskLinkUrl').value
    $('taskLinkUrl').value = ''
    doImportVideo($('importCourse').value, $('importPreset').value, null, url)
  })
  $('cancelActiveGenBtn').addEventListener('click', async () => {
    try {
      await api('generate-cancel')
      toast('已请求取消当前 AI 生成任务')
    } catch (err) { toast(err, 'error') }
  })

  // Library events
  $('libSearchBtn').addEventListener('click', runFullTextSearch)
  $('libSearchInput').addEventListener('keydown', e => { if (e.key === 'Enter') runFullTextSearch() })
  $('libClearSearchBtn').addEventListener('click', () => {
    $('libSearchInput').value = ''
    runFullTextSearch()
  })
  for (const chip of qsa('#libFieldChips .chip')) {
    chip.addEventListener('click', () => {
      for (const c of qsa('#libFieldChips .chip')) c.classList.remove('active')
      chip.classList.add('active')
      state.searchField = chip.dataset.field
      if ($('libSearchInput').value.trim()) runFullTextSearch()
    })
  }
  for (const id of ['libFilterCourse', 'libFilterTag', 'libFilterStart', 'libFilterEnd', 'libFavOnly']) {
    $(id).addEventListener('input', () => {
      renderLibraryList()
      if ($('libSearchInput').value.trim()) runFullTextSearch()
    })
    $(id).addEventListener('change', () => {
      renderLibraryList()
      if ($('libSearchInput').value.trim()) runFullTextSearch()
    })
  }
  $('libTrashToggle').addEventListener('click', () => {
    state.showingTrash = !state.showingTrash
    renderLibraryList()
  })
  $('libScanBtn').addEventListener('click', async () => {
    try {
      const res = await api('library/scan')
      toast(`增量扫描完成：更新 ${res.indexed}，未变 ${res.unchanged}，错误 ${res.errors}`, 'success')
      await refreshLibrary()
    } catch (err) { toast(err, 'error') }
  })
  $('libRebuildBtn').addEventListener('click', async () => {
    try {
      const res = await api('library/rebuild')
      toast(`索引重建完成：重建 ${res.indexed} 节课程`, 'success')
      await refreshLibrary()
    } catch (err) { toast(err, 'error') }
  })

  // Reader events
  $('readerPickLibBtn').addEventListener('click', () => navigate('library'))
  $('readerBackBtn').addEventListener('click', () => navigate('library'))
  $('readerFavBtn').addEventListener('click', async () => {
    if (!state.currentSession) return
    try {
      await api('library/metadata', {sessionId: state.currentSession.session_id, favorite: !state.currentSession.favorite})
      await openSessionData(state.currentSession.session_id)
      renderReader()
      refreshLibrary().catch(() => {})
    } catch (err) { toast(err, 'error') }
  })
  $('readerEditMetaBtn').addEventListener('click', () => state.currentSession && openMetadataModal(state.currentSession))
  $('readerGenerateBtn').addEventListener('click', () => state.currentSession && openGenerateModal(state.currentSession))
  $('readerGoEditorBtn').addEventListener('click', () => state.currentSession && openSessionInEditor(state.currentSession.session_id))
  for (const btn of qsa('#inspectorTabs .tab-btn')) {
    btn.addEventListener('click', () => activateInspectorTab(btn.dataset.itab))
  }
  $('transcriptFilterInput').addEventListener('input', () => state.currentSession && renderReaderTranscript(state.currentSession))

  // Editor, Versions, Reference & Export events
  $('editorPickLibBtn').addEventListener('click', () => navigate('library'))
  $('editorBackReaderBtn').addEventListener('click', () => state.currentSession && openSessionInReader(state.currentSession.session_id))
  $('editorSaveBtn').addEventListener('click', saveEditorNote)
  $('editorTextarea').addEventListener('input', scheduleEditorPreview)
  for (const btn of qsa('#editorLayoutMode .seg-btn')) {
    btn.addEventListener('click', () => {
      for (const b of qsa('#editorLayoutMode .seg-btn')) b.classList.remove('active')
      btn.classList.add('active')
      $('splitEditorWrap').className = 'split-editor mode-' + btn.dataset.mode
    })
  }
  for (const btn of qsa('#editorSubTabs .tab-btn')) {
    btn.addEventListener('click', () => {
      for (const b of qsa('#editorSubTabs .tab-btn')) b.classList.remove('active')
      btn.classList.add('active')
      for (const p of qsa('.etab-pane')) p.classList.toggle('active', p.id === 'etab-' + btn.dataset.etab)
    })
  }
  for (const btn of qsa('[data-md-insert]')) {
    btn.addEventListener('click', () => {
      const ta = $('editorTextarea')
      const text = btn.dataset.mdInsert.replace(/\\n/g, '\n')
      const start = ta.selectionStart
      ta.setRangeText(text, start, ta.selectionEnd, 'end')
      ta.focus()
      scheduleEditorPreview()
    })
  }
  for (const btn of qsa('[data-md-wrap]')) {
    btn.addEventListener('click', () => {
      const ta = $('editorTextarea')
      const wrap = btn.dataset.mdWrap
      const sel = ta.value.slice(ta.selectionStart, ta.selectionEnd) || '文本'
      ta.setRangeText(wrap + sel + wrap, ta.selectionStart, ta.selectionEnd, 'end')
      ta.focus()
      scheduleEditorPreview()
    })
  }
  $('versionRestoreBtn').addEventListener('click', async () => {
    const s = state.currentSession
    if (!s || !state.selectedVersion) return
    try {
      const res = await api('library/version-restore', {
        sessionId: s.session_id,
        version: state.selectedVersion,
        expectedRevision: s.note_revision,
      })
      toast(`已恢复为版本 v${state.selectedVersion}（新版本号 v${res.version}）`, 'success')
      await openSessionData(s.session_id)
      renderEditor()
    } catch (err) { toast(err, 'error') }
  })
  $('saveReferenceBtn').addEventListener('click', async () => {
    const s = state.currentSession
    if (!s) return
    try {
      const res = await api('library/reference-save', {sessionId: s.session_id, text: $('referenceTextarea').value})
      toast(`课件补充文本已保存并更新搜索索引（${res.characters} 字）`, 'success')
      await openSessionData(s.session_id)
    } catch (err) { toast(err, 'error') }
  })
  $('expMdSessionBtn').addEventListener('click', () => runBackendExport('markdown_session', {zip: true, includeFrontMatter: $('expFrontMatter').checked}))
  $('expMdCourseBtn').addEventListener('click', () => runBackendExport('markdown_course', {zip: true, includeFrontMatter: $('expFrontMatter').checked}))
  $('expDocxBtn').addEventListener('click', () => runBackendExport('docx'))
  $('expPdfBtn').addEventListener('click', () => runBackendExport('pdf'))
  $('expHtmlBtn').addEventListener('click', exportStandaloneHtml)

  // Settings navigation & forms
  for (const btn of qsa('#settingsSubNav .snav-item')) {
    btn.addEventListener('click', () => activateSettingsTab(btn.dataset.stab))
  }
  $('setProviderPreset').addEventListener('change', () => {
    if ($('setProviderPreset').value) {
      $('setBaseUrl').value = $('setProviderPreset').value
      $('setApiKey').value = ''
      $('setApiTestResult').hidden = true
    }
  })
  $('setFetchModelsBtn').addEventListener('click', async () => {
    const box = $('setApiTestResult')
    box.hidden = false
    box.textContent = '正在拉取模型列表…'
    try {
      const res = await api('models', {
        baseURL: $('setBaseUrl').value.trim(),
        apiKey: $('setApiKey').value.trim(),
        clearKey: $('setClearKey').checked,
      })
      $('setModelList').replaceChildren(...res.models.map(m => new Option(m, m)))
      box.textContent = res.models.length ? `已拉取 ${res.models.length} 个可用模型，可在模型输入框中选择。` : '接口返回空列表，请手动填写模型 ID。'
    } catch (err) { box.textContent = err.message }
  })
  $('setTestApiBtn').addEventListener('click', async () => {
    const box = $('setApiTestResult')
    box.hidden = false
    box.textContent = '正在测试 API 连通性…'
    try {
      const res = await api('key-test', {
        baseURL: $('setBaseUrl').value.trim(),
        apiKey: $('setApiKey').value.trim(),
        model: $('setModel').value.trim(),
        clearKey: $('setClearKey').checked,
      })
      if (res.models?.length) $('setModelList').replaceChildren(...res.models.map(m => new Option(m, m)))
      const matchMsg = res.modelAvailable === true ? ' · 所选模型可用' : res.modelAvailable === false ? ' · 注意：所选模型未出现在列表（中转站仍可能支持）' : ''
      box.textContent = `✓ 连通成功（${res.method} · ${res.latencyMs} ms${res.modelCount != null ? ` · ${res.modelCount} 个模型` : ''}${matchMsg}）`
      toast('API 连通测试通过', 'success')
    } catch (err) {
      box.textContent = `✕ ${err.message}`
      toast(err, 'error')
    }
  })
  $('settingsApiForm').addEventListener('submit', async e => {
    e.preventDefault()
    try {
      const res = await api('settings', {
        baseURL: $('setBaseUrl').value.trim(),
        apiKey: $('setApiKey').value.trim(),
        clearKey: $('setClearKey').checked,
        model: $('setModel').value.trim(),
        vision: $('setVision').checked,
        noteTemplate: $('setNoteTemplate').value,
        chunkStrategy: $('setChunkStrategy').value,
        noteRequirements: $('setNoteRequirements').value,
        notePrices: state.config?.notePrices || {},
      })
      applyInitPayload(res)
      renderSettingsView()
      toast('设置已保存（API Key 已加密存储）', 'success')
    } catch (err) { toast(err, 'error') }
  })

  // Template & price editors
  $('newTemplateBtn').addEventListener('click', () => openTemplateForm(null))
  $('tplCancelBtn').addEventListener('click', () => { $('templateEditorForm').hidden = true })
  $('templateEditorForm').addEventListener('submit', async e => {
    e.preventDefault()
    try {
      const sections = $('tplSections').value.split(/[、,，;；]/).map(s => s.trim()).filter(Boolean)
      const res = await api('template-save', {
        id: $('tplId').value.trim(),
        name: $('tplName').value.trim(),
        description: $('tplDesc').value.trim(),
        instructions: $('tplInstructions').value.trim(),
        requiredSections: sections,
      })
      state.templates = res.templates
      populateTemplateSelects()
      renderTemplatesManager()
      $('templateEditorForm').hidden = true
      toast('自定义模板已保存', 'success')
    } catch (err) { toast(err, 'error') }
  })
  $('addPriceBtn').addEventListener('click', async () => {
    const model = $('priceModel').value.trim()
    const inp = Number($('priceInput').value)
    const out = Number($('priceOutput').value)
    if (!model) return toast('请填写模型 ID', 'warning')
    if (!Number.isFinite(inp) || !Number.isFinite(out) || inp < 0 || out < 0) return toast('请填写有效的非负单价', 'warning')
    const next = {...(state.config?.notePrices || {}), [model]: {input_per_million: inp, output_per_million: out, currency: $('priceCurrency').value}}
    $('priceModel').value = $('priceInput').value = $('priceOutput').value = ''
    await saveNotePrices(next)
  })

  // Local Model Downloader
  $('verifyModelsBtn').addEventListener('click', async () => {
    try {
      toast('正在校验 SenseVoice 文件 SHA-256…')
      const res = await api('models-local', {verify: true})
      renderLocalModels(res)
      toast(res.catalog.status === 'ready' ? 'SHA-256 校验全部通过' : '部分模型缺失或校验未通过', res.catalog.status === 'ready' ? 'success' : 'warning')
    } catch (err) { toast(err, 'error') }
  })
  $('dlStartBtn').addEventListener('click', async () => {
    try {
      const res = await api('model-download-start', {replaceExisting: $('dlReplaceExisting').checked})
      renderLocalModels(res)
      toast('已开始后台下载 SenseVoice 模型')
    } catch (err) { toast(err, 'error') }
  })
  $('dlPauseBtn').addEventListener('click', () => api('model-download-pause').then(renderLocalModels).catch(err => toast(err, 'error')))
  $('dlResumeBtn').addEventListener('click', () => api('model-download-resume').then(renderLocalModels).catch(err => toast(err, 'error')))
  $('dlCancelBtn').addEventListener('click', () => api('model-download-cancel').then(renderLocalModels).catch(err => toast(err, 'error')))
  $('offlineImportBtn').addEventListener('click', async () => {
    try {
      const res = await api('model-import', {
        name: $('offlineModelName').value,
        sourcePath: $('offlineModelPath').value.trim(),
        replaceExisting: $('dlReplaceExisting').checked,
      })
      renderLocalModels(res)
      $('offlineModelPath').value = ''
      toast(`离线模型 ${res.imported.name} 校验并安装成功`, 'success')
    } catch (err) { toast(err, 'error') }
  })

  // Storage cleanup & preferences
  $('previewCleanupBtn').addEventListener('click', async () => {
    try {
      const preview = await api('storage-preview')
      state.cleanupToken = preview.token
      const box = $('cleanupPreviewBox')
      box.hidden = false
      box.replaceChildren()
      if (!preview.files.length) {
        box.append(el('p', {className: 'muted-empty', text: '当前模型目录与临时下载区无可清理缓存文件。'}))
        return
      }
      box.append(
        el('strong', {text: `可清理 ${preview.files.length} 个缓存文件（共 ${formatBytes(preview.totalBytes)}）`}),
        el('div', {className: 'mt-8'}, preview.files.map(f => el('div', {className: 'hint-text', text: `• ${f.name} (${formatBytes(f.sizeBytes)})`}))),
        el('div', {className: 'inline-bar mt-10'}, [
          el('button', {
            className: 'btn-danger btn-sm',
            text: '确认清理上述缓存',
            onClick: async () => {
              try {
                const done = await api('storage-clear', {token: state.cleanupToken})
                state.cleanupToken = null
                box.hidden = true
                toast(`已清理 ${done.filesRemoved} 个文件，释放 ${formatBytes(done.bytesFreed)}`, 'success')
                await pollNow()
                renderLocalModels(await api('models-local', {verify: false}))
              } catch (err) { toast(err, 'error') }
            },
          }),
          el('button', {className: 'btn-ghost btn-sm', text: '取消', onClick: () => { box.hidden = true }}),
        ]),
      )
    } catch (err) { toast(err, 'error') }
  })

  $('prefNotifications').addEventListener('change', async e => {
    try {
      const res = await api('notifications', {enabled: e.target.checked})
      state.preferences.notificationsEnabled = res.notificationsEnabled
      toast(res.notificationsEnabled ? '已开启提醒通知' : '已关闭提醒通知')
    } catch (err) { toast(err, 'error') }
  })
  $('prefTheme').addEventListener('change', async e => {
    try {
      const res = await api('preferences', {theme: e.target.value})
      state.preferences = res.preferences
      applyTheme(res.preferences.theme)
    } catch (err) { toast(err, 'error') }
  })

  // Diagnostics & sanitized ZIP export
  $('runDiagnosticsBtn').addEventListener('click', async () => {
    $('diagnosticsResult').replaceChildren(el('p', {className: 'muted-empty', text: '正在只读检测本机运行环境…'}))
    try {
      const report = await api('diagnostics')
      renderDiagnostics(report, 'diagnosticsResult')
    } catch (err) { toast(err, 'error') }
  })
  $('exportDiagnosticsBtn').addEventListener('click', async () => {
    try {
      const res = await api('diagnostics-export')
      triggerDownload(res.downloadUrl, res.fileName)
      toast(`脱敏诊断包已导出：${res.fileName} (${formatBytes(res.sizeBytes)})`, 'success')
    } catch (err) { toast(err, 'error') }
  })

  // Modal Forms: Generate, Metadata, Conflict, Confirm, Onboarding
  $('generateForm').addEventListener('submit', async e => {
    e.preventDefault()
    if (!state.genTarget) return
    $('modalGenerate').close()
    try {
      await api('generate-start', {
        course: state.genTarget.course,
        sessionId: state.genTarget.sessionId,
        templateId: $('genTemplate').value,
        chunkStrategy: $('genStrategy').value,
        userRequirements: $('genRequirements').value.trim(),
        expectedRevision: state.genTarget.revision,
        forceRefresh: $('genForceRefresh').checked,
        ...destinationPayload(),
      })
      toast(`已开始后台生成《${state.genTarget.course}》笔记，可在任务中心查看实时进度`, 'success')
      navigate('tasks')
      await pollNow()
    } catch (err) { toast(err, 'error') }
  })

  $('metadataForm').addEventListener('submit', async e => {
    e.preventDefault()
    if (!state.metaTargetSid) return
    try {
      const tags = $('metaTags').value.split(/[,，;；]/).map(s => s.trim()).filter(Boolean)
      await api('library/metadata', {
        sessionId: state.metaTargetSid,
        semester: $('metaSemester').value.trim() || null,
        teacher: $('metaTeacher').value.trim() || null,
        week: $('metaWeek').value.trim() || null,
        section: $('metaSection').value.trim() || null,
        tags,
        favorite: $('metaFavorite').checked,
      })
      $('modalMetadata').close()
      toast('课程元信息已更新', 'success')
      await refreshLibrary()
      if (state.currentSession?.session_id === state.metaTargetSid) {
        await openSessionData(state.metaTargetSid)
        if (state.view === 'reader') renderReader()
      }
    } catch (err) { toast(err, 'error') }
  })

  // Conflict modal handlers
  const finishConflict = async choice => {
    const c = state.pendingConflict
    if (!c) return
    try {
      if (c.manualSaveConflict) {
        if (choice === 'keep_mine') {
          $('modalConflict').close()
          await openSessionData(c.sessionId)
          renderEditor()
          return
        }
        const text = $('conflictGeneratedText').value
        await api('library/note-save', {sessionId: c.sessionId, markdown: text, expectedRevision: c.currentRevision})
        $('modalConflict').close()
        toast('冲突已解决并保存', 'success')
        await openSessionData(c.sessionId)
        renderEditor()
        return
      }
      await api('generate-resolve-conflict', {
        sessionId: c.sessionId,
        choice,
        markdown: choice === 'save_merged' ? $('conflictGeneratedText').value : undefined,
      })
      $('modalConflict').close()
      toast('版本冲突已解决', 'success')
      await openSessionData(c.sessionId)
      if (state.view === 'reader') renderReader()
      if (state.view === 'editor') renderEditor()
      await refreshLibrary()
    } catch (err) { toast(err, 'error') }
  }
  $('conflictKeepMineBtn').addEventListener('click', () => finishConflict('keep_mine'))
  $('conflictUseGeneratedBtn').addEventListener('click', () => finishConflict('use_generated'))
  $('conflictSaveMergedBtn').addEventListener('click', () => finishConflict('save_merged'))

  $('confirmOkBtn').addEventListener('click', async () => {
    const fn = state.confirmAction
    state.confirmAction = null
    $('modalConfirm').close()
    if (fn) {
      try { await fn() } catch (err) { toast(err, 'error') }
    }
  })

  // Onboarding wizard controls
  $('onbPreset').addEventListener('change', () => {
    if ($('onbPreset').value) $('onbBaseUrl').value = $('onbPreset').value
  })
  $('onbRunDiagBtn').addEventListener('click', async () => {
    $('onbDiagSummary').replaceChildren(el('p', {className: 'muted-empty', text: '正在检测本机环境…'}))
    try {
      renderDiagnostics(await api('diagnostics'), 'onbDiagSummary')
    } catch (err) { toast(err, 'error') }
  })
  $('onbTestSaveBtn').addEventListener('click', async () => {
    $('onbApiMsg').textContent = '正在测试连通性并加密保存…'
    try {
      const baseURL = $('onbBaseUrl').value.trim()
      const apiKey = $('onbApiKey').value.trim()
      const model = $('onbModel').value.trim()
      const test = await api('key-test', {baseURL, apiKey, model})
      const saved = await api('settings', {...state.config, baseURL, apiKey, model})
      applyInitPayload(saved)
      $('onbApiMsg').textContent = `✓ 测试通过（${test.latencyMs} ms）并已通过 DPAPI 加密保存`
      toast('模型配置测试通过并已安全保存', 'success')
    } catch (err) {
      $('onbApiMsg').textContent = `✕ ${err.message}`
      toast(err, 'error')
    }
  })
  $('onbDownloadModelBtn').addEventListener('click', async () => {
    try {
      renderLocalModels(await api('model-download-start', {replaceExisting: false}))
      toast('已启动 SenseVoice 后台下载')
    } catch (err) { toast(err, 'error') }
  })
  const completeOnboarding = async () => {
    try {
      const res = await api('preferences', {onboardingCompleted: true})
      state.preferences = res.preferences
    } catch {}
    $('modalOnboarding').close()
  }
  $('onbSkipTop').addEventListener('click', completeOnboarding)
  $('onbSkipBtn').addEventListener('click', completeOnboarding)
  $('onbPrevBtn').addEventListener('click', () => {
    if (state.onbStep > 1) { state.onbStep--; syncOnboardingStep() }
  })
  $('onbNextBtn').addEventListener('click', () => {
    if (state.onbStep < 4) { state.onbStep++; syncOnboardingStep() }
    else completeOnboarding()
  })
}

function activateSettingsTab(name) {
  for (const b of qsa('#settingsSubNav .snav-item')) b.classList.toggle('active', b.dataset.stab === name)
  for (const p of qsa('.stab-pane')) p.classList.toggle('active', p.id === 'stab-' + name)
}

async function boot() {
  for (const selId of ['setProviderPreset', 'onbPreset']) {
    const sel = $(selId)
    for (const [label, url] of Object.entries(PROVIDER_TEMPLATES)) sel.add(new Option(label, url))
  }
  bindEvents()
  try {
    const data = await reloadInit()
    for (const selId of ['dashPreset', 'taskPreset', 'screenPreset', 'importPreset']) {
      const sel = $(selId)
      sel.replaceChildren()
      for (const [id, label] of Object.entries(data.presets || {})) sel.add(new Option(label, id))
    }
    await refreshLibrary()
    refreshWindows().catch(() => {})
    pollLoop()
    if (!state.preferences.onboardingCompleted && state.sessions.length === 0) {
      openOnboarding(1)
    }
  } catch (err) {
    toast(err, 'error')
  }
}

boot()
