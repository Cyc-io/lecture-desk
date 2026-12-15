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
  home: '请在云课堂首页点击“课堂实录”，并点开具体视频播放页面后再开始处理。',
  library: '当前停留在课程列表页，必须点进具体视频播放页面后才能解析或录制视频。',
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
  selectedSessionIds: new Set(),
  stagedCourseware: null,
  currentSlideDeck: null,
  currentReviewEstimate: null,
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
  userPickedTab: false,
  region: null,
  importing: false,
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
  dashEntry: 'cloud_offline',
  wxTerms: [],
  wxCourses: [],
  wxVideos: [],
  wxSelectedVideoIds: new Set(),
  wxLoading: false,
  offlineTracks: [],
  offlineRecommendation: null,
  offlineLocalFiles: [],
  offlineLocalPaths: [],
  resourcePolicy: null,
  storageDetail: null,
  wasOfflineBusy: false,
  readerVideoOpen: false,
  readerFloating: false,
  lastSavedPosAt: 0,
  matchedLessonMeta: null,
  updateInfo: null,
  updatePollTimer: null,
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
  const citeRe = /(\[\d{1,3}:\d{2}(?::\d{2})?\]|\[(?:视频|课堂|PPT|用户打点|参考课件|课件|OCR)\s+[^\]\n]+\])/g
  const walker = document.createTreeWalker(target, NodeFilter.SHOW_TEXT)
  const nodes = []
  while (walker.nextNode()) {
    const n = walker.currentNode
    if (n.parentElement?.closest('.katex, code, pre, button')) continue
    if (citeRe.test(n.data)) nodes.push(n)
    citeRe.lastIndex = 0
  }
  if (interactiveCitations) renderNoteTimeline(noteTimelineEntries(nodes))
  for (const node of nodes) {
    node.data = withoutTimeCitations(node.data)
    if (!interactiveCitations) continue
    const parts = node.data.split(citeRe)
    if (parts.length <= 1) continue
    const frag = document.createDocumentFragment()
    const citation = part => el('button', {
      type: 'button', className: 'cite-chip', text: citationLabel(part),
      title: '点击定位到 ' + part, onClick: () => jumpToCitation(part),
    })
    for (let i = 0; i < parts.length; i++) {
      if (i % 2 === 0) {
        if (parts[i]) frag.append(document.createTextNode(parts[i]))
        continue
      }
      frag.append(citation(parts[i]))
      // Preserve every original target while folding runs of citations in older notes.
      const extra = []
      while (i + 2 < parts.length && /^[\s、,，;；]*$/.test(parts[i + 1])) {
        i += 2
        extra.push(citation(parts[i]))
      }
      if (extra.length) {
        const more = el('span', {hidden: true}, extra)
        const toggle = el('button', {
          type: 'button', className: 'cite-chip', text: '+' + extra.length,
          'aria-expanded': 'false', title: '展开或收起更多来源',
          onClick: () => {
            more.hidden = !more.hidden
            toggle.textContent = more.hidden ? '+' + extra.length : '收起'
            toggle.setAttribute('aria-expanded', String(!more.hidden))
          },
        })
        frag.append(toggle, more)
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

function navigate(view, readerOptions = {}) {
  if (state.view === 'editor' && state.editorDirty && view !== 'editor') {
    if (!window.confirm('当前编辑器有未保存的笔记更改，确定离开吗？')) return
    state.editorDirty = false
  }
  state.view = view
  for (const v of qsa('.view')) v.classList.toggle('active', v.id === 'view-' + view)
  for (const b of qsa('#mainNav .nav-item')) {
    const selected = b.dataset.view === (['reader', 'editor'].includes(view) ? 'library' : view)
    b.classList.toggle('active', selected)
    if (selected) b.setAttribute('aria-current', 'page')
    else b.removeAttribute('aria-current')
  }
  const activeEl = $('view-' + view)
  $('pageHeading').textContent = activeEl?.dataset.title || '工作台'
  setNavigation(false)
  window.scrollTo(0, 0)
  $('workspace').focus({preventScroll: true})

  if (view === 'library') refreshLibrary().catch(err => toast(err, 'error'))
  if (view === 'tasks') refreshWindows().catch(() => {})
  if (view === 'evaluation') refreshEvalState().catch(() => {})
  if (view === 'settings') renderSettingsView()
  if (view === 'reader' && state.currentSession) renderReader(readerOptions)
  if (view === 'editor' && state.currentSession) {
    renderEditor()
    selectEditorTab('markdown')
  }
}

function setCourseMode(mode) {
  if (!state.currentSession) return navigate('library')
  if (mode === 'read') {
    if (state.view !== 'reader') navigate('reader')
    return
  }
  if (state.view !== 'editor') navigate('editor')
  selectEditorTab(mode === 'export' ? 'export' : 'markdown')
}

function selectEditorTab(name) {
  const exporting = name === 'export'
  $('editorSubTabs').hidden = exporting
  $('editorLayoutMode').hidden = exporting
  $('editorSaveBtn').hidden = exporting
  for (const button of qsa('#editorShell [data-course-mode]')) {
    button.classList.toggle('active', button.dataset.courseMode === (exporting ? 'export' : 'edit'))
  }
  for (const button of qsa('#editorSubTabs .tab-btn')) button.classList.toggle('active', button.dataset.etab === name)
  for (const pane of qsa('.etab-pane')) pane.classList.toggle('active', pane.id === 'etab-' + name)
}

// ------------------------------------------------------------------
// Privacy Hint & Security Status Helpers
// ------------------------------------------------------------------
function destinationPayload(cfg = state.config) {
  return {
    baseURL: cfg.baseURL,
    model: cfg.model,
    vision: Boolean(cfg.vision),
    astraDirectVideo: Boolean(cfg.astraDirectVideo),
  }
}

function updatePrivacyHints() {
  if (!state.config) return
  const ks = state.keyStatus || {}
  const defaultUrl = PROVIDER_TEMPLATES['阿里百炼 · 北京']
  const material = state.config.vision ? '逐字稿、打点、课件文字和 PPT 关键帧' : '逐字稿、打点和课件文字'
  const buildMsg = autoChecked => {
    if (state.config.offlineOnly) return '仅本地离线 · 不调用模型，录音和逐字稿保存在本机。'
    if (ks.needsMigration && !ks.protected) {
      return '检测到旧版明文密钥，请前往“设置与诊断”一键迁移至 Windows DPAPI 保护存储后再调用模型。'
    }
    if (!state.config.hasKey && state.config.baseURL === defaultUrl && autoChecked) {
      return '尚未配置 API Key。播完将保留本地录音与逐字稿，生成笔记前请先完成模型设置。'
    }
    return autoChecked
      ? `播完将把${material}发送至 ${state.config.baseURL}（${state.config.model}），音频始终留在本机。`
      : '播完自动停录，所有素材仅保存在本机。'
  }
  const autoGen = $('taskAutoGen')?.checked ?? $('dashAutoGen')?.checked ?? true
  if ($('dashPrivacyHint')) $('dashPrivacyHint').textContent = buildMsg(autoGen)
  if ($('taskPrivacyHint')) $('taskPrivacyHint').textContent = buildMsg(autoGen)
}

function profileById(id) {
  return state.config.modelProfiles.find(p => p.id === id)
}

function profileStatus(p) {
  if (!p) return ['offline', '纯离线']
  return p.hasKey || ['localhost', '127.0.0.1', '[::1]'].includes(new URL(p.baseURL).hostname)
    ? ['ready', '已就绪'] : ['missing', '未配密钥']
}

function showProfiles(open) {
  $('profileMenu').hidden = !open
  $('topKeyPill').setAttribute('aria-expanded', String(open))
}

async function changeProfile(profileId, remove = false) {
  try {
    const result = await api(remove ? 'profile-delete' : 'profile-switch',
      profileId ? {profileId} : {offlineOnly: true})
    $('offUseAstraVideo').checked = false
    applyInitPayload(result)
    renderSettingsView()
    showProfiles(false)
    toast(remove ? '方案已删除' : '已切换至' + $('topKeyText').textContent, 'success')
  } catch (err) { toast(err, 'error') }
}

function updateTopSecurityIndicators() {
  const cfg = state.config
  const active = cfg.offlineOnly ? null : profileById(cfg.activeProfileId)
  const [status, label] = profileStatus(active)
  const title = active ? active.name + ' · ' + active.model + ' · ' + label : '仅本地离线'
  $('topKeyText').textContent = active ? active.name + ' · ' + active.model : title
  $('topKeyPill').setAttribute('aria-label', '切换模型方案，' + title)
  $('topKeyPill').title = '切换模型方案 · ' + title
  $('topKeyPill').dataset.status = status
  $('navSettingsDot').hidden = !state.keyStatus?.needsMigration
  $('profileTest').disabled = !active
  $('profileLatency').textContent = active ? '测速可能产生少量费用' : '不调用 API'
  $('profileOptions').replaceChildren(...[...cfg.modelProfiles, null].map(p => {
    const [kind, info] = profileStatus(p)
    const selected = active === p
    return el('button', {className: 'profile-option', dataset: {status: kind},
      'aria-pressed': String(selected), onClick: () => selected ? showProfiles(false) : changeProfile(p?.id)}, [
      el('span', {className: 'profile-dot'}),
      el('span', {}, [
        el('strong', {text: (selected ? '✓ ' : '') + (p?.name || '仅本地离线')}),
        el('small', {text: p ? p.model + ' · ' + info + ' · ' + new URL(p.baseURL).host : '不调用 API'}),
      ]),
    ])
  }))
}

function editProfile(p, copy = false) {
  const id = copy ? '' : p?.id || ''
  const select = $('profileEdit')
  select.replaceChildren(...state.config.modelProfiles.map(item => new Option(
    item.name + (!state.config.offlineOnly && item.id === state.config.activeProfileId ? ' · 当前' : ''), item.id)))
  if (!id) select.add(new Option('新方案（未保存）', ''))
  select.value = id
  $('profileCopy').disabled = $('profileDelete').disabled = !id
  $('profileActivate').disabled = !id || (!state.config.offlineOnly && id === state.config.activeProfileId)
  $('profileName').value = copy ? p.name.slice(0, 60) + ' 副本' : p?.name || ''
  $('setBaseUrl').value = p?.baseURL || ''
  $('setProviderPreset').value = Object.values(PROVIDER_TEMPLATES).includes(p?.baseURL) ? p.baseURL : ''
  $('setModel').value = p?.model || ''
  $('mediaPermissions').open = Boolean(p?.vision || (id && p.astraDirectVideo))
  $('setVision').checked = Boolean(p?.vision)
  $('setAstraDirectVideoDetails').open = $('setAstraDirectVideo').checked = Boolean(id && p.astraDirectVideo)
  state.editPrices = p?.notePrices || {}
  resetEndpointFields()
  if (!id) $('profileName').focus()
}

function resetEndpointFields() {
  $('setApiKey').value = ''
  $('setClearKey').checked = false
  $('setApiTestResult').hidden = true
  setModels([])
  const address = $('setBaseUrl').value.trim().replace(/\/+$/, '')
  const known = state.config.modelProfiles.find(p => p.baseURL === address)
  $('setApiKey').placeholder = known?.hasKey ? '已保存 · 留空复用该地址密钥' : '同地址留空复用，本地无鉴权服务可留空'
  renderDpapiBanner(known)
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
                const tabId = $('taskBrowserTab')?.value || ''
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

  const liveAlerts = [...(singleRec ? [s] : []), ...isolated].flatMap(item =>
    (item.health?.alerts || []).filter(a => a.code === 'audio_silent')
      .map(a => (item.course ? item.course + ' · ' : '') + a.message))
  $('liveVoiceWarning').hidden = !liveAlerts.length
  $('liveVoiceWarning').textContent = liveAlerts.join(' ')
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
  $('sidebarStatus').dataset.active = String(anyRec || genActive || Boolean(s.importing))
  dot.className = 'status-dot ' + (anyRec ? 'live' : genActive || s.importing ? 'busy' : 'idle')
  if (singleRec) {
    $('sidebarStateLabel').textContent = `录制中 · ${formatDuration(s.elapsed)}`
  } else if (isolated.length) {
    $('sidebarStateLabel').textContent = `并行录课（${isolated.length} 门）`
  } else if (s.importing) {
    $('sidebarStateLabel').textContent = s.importing
  } else if (s.progress) {
    $('sidebarStateLabel').textContent = s.progress
  } else {
    $('sidebarStateLabel').textContent = genActive ? '正在生成笔记' : '准备就绪'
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
      ? `录制中 ${formatDuration(s.elapsed)}`
      : `并行录课 ${isolated.length} 门`
  } else {
    navBadge.hidden = true
    $('topLivePill').hidden = true
  }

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
    $('taskImportProgress').hidden = false
    $('taskImportProgress').textContent = s.importing
  } else if (!state.importing) {
    $('taskImportProgress').hidden = true
  }


  // Active recording cards in Task Center
  renderActiveRecordingList(s)
  renderOfflineTasks(s)
  renderGenerationTasks(s)
  if (s.resourcePolicy) renderResourcePolicySummary(s.resourcePolicy)
  if (s.modelDownload) renderModelDownloadState(s.modelDownload)
  if (state.view === 'settings' && s.storage && !state.storageDetail) renderStorageStats(s.storage)

  const offlineBusy = (s.offlineTasks || []).some(t => t.status === 'running' || t.status === 'queued')
  if (state.wasOfflineBusy && !offlineBusy) {
    refreshLibrary().catch(() => {})
    if (state.currentSession) openSessionData(state.currentSession.session_id).then(() => state.view === 'reader' && renderReader()).catch(() => {})
  }
  state.wasOfflineBusy = offlineBusy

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

function directSummary(result) {
  if (!result) return null
  const usage = result.usage
  const cleanup = result.remoteDeleted === true ? '已清理云端临时文件'
    : result.remoteDeleted === false ? '云端文件删除未确认，请核对服务商的 Files 存储' : ''
  if (!usage && !cleanup) return null
  const cost = usage?.cost == null ? '费用未知' : `${usage.cost_is_estimate ? '预估' : ''}${usage.cost.toFixed(4)} ${usage.currency || 'USD'}`
  const tokens = usage ? `Token 输入 ${usage.input_tokens} / 输出 ${usage.output_tokens} · ${cost}` : ''
  return el('p', {className: 'hint-text', text: [cleanup, tokens].filter(Boolean).join(' · ')})
}

const ignoredVoiceTasks = new Set()
try {
  const stored = JSON.parse(localStorage.getItem('ld_ignored_voice_tasks'))
  if (Array.isArray(stored)) stored.forEach(id => ignoredVoiceTasks.add(id))
} catch {}

function renderDashboardVoiceWarning(task) {
  const box = $('dashVoiceWarning')
  const id = task?.taskId
  const message = task?.status === 'completed' && task.result?.voiceWarning
  box.hidden = !id || !message || ignoredVoiceTasks.has(id)
  if (box.hidden) return
  if (box.dataset.task !== id || box.dataset.course !== task.course) {
    box.dataset.task = id
    box.dataset.course = task.course
    showVoiceWarning($('dashVoiceMessage'), message, task.mode, task.course)
  }
}

function dismissDashboardVoiceWarning() {
  const box = $('dashVoiceWarning')
  if (!box.dataset.task) return
  ignoredVoiceTasks.add(box.dataset.task)
  box.hidden = true
  try { localStorage.setItem('ld_ignored_voice_tasks', JSON.stringify([...ignoredVoiceTasks].slice(-100))) } catch {}
}

function renderOfflineTasks(s) {
  const list = $('offlineTaskList')
  if (!list) return
  const tasks = s.offlineTasks || []
  renderDashboardVoiceWarning(tasks[0])
  const activeCount = tasks.filter(t => t.status === 'running' || t.status === 'queued' || t.status === 'paused').length
  const completedCount = tasks.filter(t => t.status === 'completed').length
  $('offlineQueueSummary').textContent = activeCount ? `进行中 ${activeCount} 项 · 共 ${tasks.length} 条` : (tasks.length ? `共 ${tasks.length} 条历史记录` : '当前无离线解析任务')
  const clearDoneBtn = $('clearCompletedTasksBtn')
  if (clearDoneBtn) {
    clearDoneBtn.hidden = completedCount === 0
    clearDoneBtn.textContent = completedCount ? `一键清除已完成 (${completedCount})` : '一键清除已完成'
  }
  list.replaceChildren()
  if (!tasks.length) {
    list.append(el('p', {className: 'muted-empty', text: '在工作台开始处理后，可在这里查看进度。'}))
    return
  }
  const statusMap = {
    queued: ['排队中', 'info'],
    running: ['处理中', 'running'],
    paused: ['已暂停', 'warn'],
    completed: ['已完成', 'completed'],
    failed: ['失败', 'failed'],
    cancelled: ['已取消', 'warn'],
    interrupted: ['异常中断（可续传）', 'warn'],
  }
  const modeMap = {fast_text: '极速文字', full_multimedia: '完整图文', assets_only: '仅保存素材'}
  const stageSym = {done: '✓', running: '●', pending: '○', skipped: '–', failed: '✕'}

  for (const t of tasks.slice(0, 30)) {
    const [lbl, cls] = statusMap[t.status] || [t.status, '']
    const actions = []
    if (t.status === 'running' || t.status === 'queued') {
      actions.push(el('button', {
        className: 'btn-secondary btn-sm', text: '暂停',
        onClick: () => api('offline-task-pause', {taskId: t.taskId}).then(pollNow).catch(err => toast(err, 'error')),
      }))
      actions.push(el('button', {
        className: 'btn-danger-ghost btn-sm', text: '取消',
        onClick: () => api('offline-task-cancel', {taskId: t.taskId}).then(pollNow).catch(err => toast(err, 'error')),
      }))
    } else if (t.status === 'paused') {
      actions.push(el('button', {
        className: 'btn-primary btn-sm', text: '恢复',
        onClick: () => api('offline-task-resume', {taskId: t.taskId}).then(pollNow).catch(err => toast(err, 'error')),
      }))
      actions.push(el('button', {
        className: 'btn-danger-ghost btn-sm', text: '取消',
        onClick: () => api('offline-task-cancel', {taskId: t.taskId}).then(pollNow).catch(err => toast(err, 'error')),
      }))
    } else if (t.status === 'failed' || t.status === 'cancelled' || t.status === 'interrupted') {
      if (t.directVideo) {
        actions.push(el('button', {
          className: 'btn-secondary btn-sm', text: '重新确认上传',
          onClick: () => {
            if (t.sessionId) openSessionInReader(t.sessionId)
            else { navigate('dashboard'); setDashboardEntry('local_mp4') }
          },
        }))
      } else {
        actions.push(el('button', {
          className: 'btn-primary btn-sm', text: '断点重试',
          onClick: () => api('offline-task-retry', {taskId: t.taskId}).then(() => { toast('已从最近完成阶段继续'); return pollNow() }).catch(err => toast(err, 'error')),
        }))
      }
    }
    if (t.status === 'completed' && t.sessionId) {
      actions.push(el('button', {
        className: 'btn-primary btn-sm', text: '打开阅读器',
        onClick: () => openSessionInReader(t.sessionId),
      }))
    }
    if (['completed', 'failed', 'cancelled', 'interrupted'].includes(t.status)) {
      actions.push(el('button', {
        className: 'btn-ghost btn-sm',
        text: '删除',
        onClick: () => api('offline-task-delete', {taskId: t.taskId}).then(() => {
          toast('已移除任务记录')
          return pollNow()
        }).catch(err => toast(err, 'error')),
      }))
    }

    const displayedStages = (t.stages || []).filter(st => !t.directVideo || st.status !== 'skipped')
    const stageRows = displayedStages.map(st => el('div', {className: `stage-row ${st.status}`}, [
      el('span', {className: 'st-sym', text: stageSym[st.status] || '○'}),
      el('span', {text: st.label}),
      el('span', {className: 'st-pct', text: st.status === 'skipped' ? '跳过' : st.status === 'done' ? '100%' : st.status === 'running' ? `${Math.round(st.progress || 0)}%` : ''}),

    ]))

    let dlLine = ''
    if (t.download && t.download.bytesTotal > 0 && t.status === 'running') {
      dlLine = `下载 ${formatBytes(t.download.bytesDone)} / ${formatBytes(t.download.bytesTotal)} · ${formatBytes(t.download.speedBps || 0)}/s`
        + (t.download.etaSeconds != null ? ` · 预计剩余 ${Math.ceil(t.download.etaSeconds)} 秒` : '')
    }
    const activeDetail = (t.stages || []).find(st => st.status === 'running')?.detail || ''

    list.append(el('div', {className: 'task-item'}, [
      el('div', {className: 'task-item-head'}, [
        el('div', {className: 'inline-gap'}, [
          el('strong', {text: t.course || '离线课程'}),
          el('span', {className: `badge ${cls}`, text: lbl}),
          el('span', {className: 'tag-subtle', text: t.directVideo ? 'GPT-6.3 Astra' : modeMap[t.mode] || t.mode}),
          t.createdAt ? el('span', {className: 'tag-subtle', text: `发起于 ${formatDateTime(t.createdAt)}`}) : null,
          t.timeRanges ? el('span', {className: 'tag-subtle', text: '自定义区间'}) : null,
        ]),
        el('div', {className: 'inline-gap'}, actions),
      ]),
      el('div', {className: 'stage-checklist'}, stageRows),
      t.result?.voiceWarning ? el('div', {className: 'notice-yellow', text: t.result.voiceWarning}) : null,
      t.directVideo ? directSummary(t.result) : null,
      dlLine ? el('p', {className: 'hint-text mt-8', text: dlLine}) : null,
      activeDetail ? el('p', {className: 'hint-text mt-8', text: activeDetail}) : null,
      t.error ? el('p', {className: 'hint-text mt-8', text: t.error}) : null,
    ]))
  }
}

function renderResourcePolicySummary(pol) {
  if (!pol) return
  state.resourcePolicy = pol
  if ($('policyActiveBadge')) $('policyActiveBadge').textContent = `${pol.name}（网络 ${pol.netConcurrency} / CPU ${pol.cpuConcurrency} / AI ${pol.aiConcurrency}）`
  if ($('policyActiveDesc')) $('policyActiveDesc').textContent = `${pol.description} · ASR ${pol.asrThreads} 线程 · 队列上限 ${pol.queueSize}`
  for (const btn of qsa('#policySelector .seg-btn')) {
    btn.classList.toggle('active', btn.dataset.policy === pol.id)
  }
  if ($('policyNetConc') && document.activeElement !== $('policyNetConc')) $('policyNetConc').value = pol.netConcurrency
  if ($('policyCpuConc') && document.activeElement !== $('policyCpuConc')) $('policyCpuConc').value = pol.cpuConcurrency
  if ($('policyAiConc') && document.activeElement !== $('policyAiConc')) $('policyAiConc').value = pol.aiConcurrency
}

function setDashboardEntry(entry) {
  entry = entry === 'local_mp4' ? 'local_mp4' : 'cloud_offline'
  state.dashEntry = entry
  for (const card of qsa('#dashEntryHero [data-entry]')) {
    card.classList.toggle('active', card.dataset.entry === entry)
    card.setAttribute('aria-pressed', String(card.dataset.entry === entry))
  }
  const isWx = entry === 'cloud_offline'
  $('entryTitle').textContent = '开始处理课程'
  $('campusNotice').hidden = entry === 'local_mp4'
  if (entry === 'local_mp4') {
    prefill('off', cleanCourseName(state.offlineLocalFiles[0]?.name || $('offLocalPathInput').value.split(/[;；\n]/)[0], true))
  } else {
    syncWxCourseName()
  }
  $('offlineComposerPanel').hidden = false
  if ($('offWxSourcePanel')) $('offWxSourcePanel').hidden = !isWx
  $('offLocalSourceBar').hidden = entry !== 'local_mp4'
  $('offDuplicateBanner').hidden = true
  $('offComposerTitle').textContent = isWx ? '微信小程序课程回放' : '本地文件'
  updateOfflineModeUI()
  refreshModeRecommendation().catch(() => {})
  if (isWx && state.evalState?.loggedIn && !state.wxCourses.length && !state.wxLoading) {
    loadWxCourses().catch(() => {})
  }
}

function syncWxCourseName() {
  if (state.dashEntry !== 'cloud_offline') return
  const selectedIds = [...state.wxSelectedVideoIds]
  const courseId = $('offWxCourse')?.value || ''
  const courseObj = state.wxCourses.find(c => c.classId === courseId)
  if (!courseObj) return
  if (selectedIds.length === 1) {
    const vid = state.wxVideos.find(v => v.id === selectedIds[0])
    if (vid) {
      const wk = vid.week ? `第${vid.week}周 ` : ''
      prefill('off', `${courseObj.courseName} · ${wk}${vid.videoInfoName || ''}`.trim())
      return
    }
  }
  prefill('off', courseObj.courseName || '')
}

function renderWxLoginState(st) {
  if (!st) return
  const badge = $('offWxAuthBadge')
  if (badge) {
    badge.textContent = st.loggedIn
      ? `已登录 · ${st.userName || st.userId}`
      : (st.captureRunning ? '正在等待微信打开小程序…' : '未登录')
    badge.classList.toggle('is-ok', Boolean(st.loggedIn))
  }
  if ($('offWxLoginBtn')) $('offWxLoginBtn').disabled = Boolean(st.captureRunning)
  if ($('offWxStopLoginBtn')) $('offWxStopLoginBtn').hidden = !st.captureRunning
  const line = $('offWxStatusLine')
  if (line) {
    if (st.captureError) line.textContent = st.captureError
    else if (st.captureMessage && st.captureRunning) line.textContent = st.captureMessage
    else if (st.loggedIn) line.textContent = `已登录：${st.userName || st.userId}。选择学期与课程即可加载全部录播回放列表。`
    else line.textContent = '点击「微信打开即登录」后，在 PC 微信打开学校小程序即可自动获取全部已选课程与回放列表。'
  }
}

function renderWxVideoList() {
  const box = $('offWxVideoList')
  const countEl = $('offWxVideoCount')
  if (!box) return
  box.replaceChildren()
  const videos = state.wxVideos || []
  if (!videos.length) {
    box.append(el('p', {
      className: 'muted-empty',
      text: state.wxLoading ? '正在从教务系统加载全部周次的课程回放列表…' : '该课程暂未查到已开放的回放视频。',
    }))
    if (countEl) countEl.textContent = state.wxLoading ? '正在加载回放列表…' : '共 0 节回放视频'
    syncWxCourseName()
    return
  }
  for (const v of videos) {
    const row = el('div', {className: 'eval-task-row'})
    const label = el('label')
    label.addEventListener('mousedown', e => e.preventDefault())
    const cb = document.createElement('input')
    cb.type = 'checkbox'
    cb.value = v.id
    cb.checked = state.wxSelectedVideoIds.has(v.id)
    cb.addEventListener('change', () => {
      if (cb.checked) state.wxSelectedVideoIds.add(v.id)
      else state.wxSelectedVideoIds.delete(v.id)
      if (countEl) countEl.textContent = `共 ${videos.length} 节回放 · 已勾选 ${state.wxSelectedVideoIds.size} 节`
      syncWxCourseName()
    })
    const weekLabel = v.week ? `第 ${v.week} 周${v.weekDay ? ' 周' + v.weekDay : ''}` : ''
    const title = [weekLabel, v.videoInfoName || v.startTime, v.classroomName, v.teacherNames].filter(Boolean).join(' · ')
    label.append(cb, el('span', {text: title}))
    row.append(label, el('span', {className: 'eval-task-meta', text: v.courseName || ''}))
    box.append(row)
  }
  if (countEl) countEl.textContent = `共 ${videos.length} 节回放 · 已勾选 ${state.wxSelectedVideoIds.size} 节`
  syncWxCourseName()
}

async function loadWxCourses(schoolYear = '', term = '') {
  if (state.wxLoading) return
  state.wxLoading = true
  try {
    const res = await api('wx-courses', {schoolYear, term})
    state.wxTerms = res.terms || []
    state.wxCourses = res.courses || []
    const termSel = $('offWxTerm')
    if (termSel) {
      termSel.replaceChildren()
      for (const t of state.wxTerms) {
        termSel.add(new Option(t.label + (t.isCurrent ? '（当前）' : ''), `${t.schoolYear}|${t.term}`))
      }
      if (res.selectedYear && res.selectedTerm) {
        termSel.value = `${res.selectedYear}|${res.selectedTerm}`
      }
    }
    const courseSel = $('offWxCourse')
    if (courseSel) {
      courseSel.replaceChildren()
      if (!state.wxCourses.length) {
        courseSel.add(new Option('当前学期暂无已录制课程', ''))
      } else {
        for (const c of state.wxCourses) {
          const wkCount = c.weeks?.length ? ` · ${c.weeks.length}周有回放` : ''
          const teacher = c.teacherNames ? `（${c.teacherNames}${wkCount}）` : ''
          courseSel.add(new Option(`${c.courseName}${teacher}`, c.classId))
        }
      }
    }
    state.wxLoading = false
    if (state.wxCourses.length) {
      await loadWxCourseVideos()
    } else {
      state.wxVideos = []
      state.wxSelectedVideoIds.clear()
      renderWxVideoList()
    }
  } catch (err) {
    state.wxLoading = false
    if ($('offWxStatusLine')) $('offWxStatusLine').textContent = err.message
    throw err
  }
}

async function loadWxCourseVideos() {
  const classId = $('offWxCourse')?.value || ''
  const courseObj = state.wxCourses.find(c => c.classId === classId)
  state.wxSelectedVideoIds.clear()
  state.wxVideos = []
  if (!courseObj) {
    renderWxVideoList()
    return
  }
  state.wxLoading = true
  renderWxVideoList()
  try {
    const res = await api('wx-videos', {
      classId: courseObj.classId,
      schoolYear: courseObj.schoolYear,
      term: courseObj.term,
      weeks: courseObj.weeks || [],
    })
    state.wxVideos = res.videos || []
  } finally {
    state.wxLoading = false
    renderWxVideoList()
  }
}

function updateOfflineModeUI() {
  const mode = $('offMode').value
  $('offAssetsGroup').hidden = mode !== 'assets_only'
  $('offTemplate').disabled = mode === 'assets_only'
  const astraEnabled = Boolean(state.config?.astraDirectVideo)
  const canShowAstra = astraEnabled && state.dashEntry === 'local_mp4' && mode !== 'assets_only'
  const astraRow = $('offAstraVideoRow')
  const astraChk = $('offUseAstraVideo')
  if (astraRow && astraChk) {
    astraRow.hidden = !canShowAstra
    if (!canShowAstra) astraChk.checked = false
  }
  const useAstra = Boolean(canShowAstra && astraChk?.checked)
  $('offPrivacyNote').textContent = state.config?.offlineOnly ? '仅在本机处理，不调用模型。' : mode === 'assets_only'
    ? '仅在本机保存素材，稍后可生成笔记。'
    : useAstra
      ? `完整视频将发送至 ${state.config.baseURL}，提交前需授权。`
      : state.config?.hasKey ? `本机转写 · 生成笔记时发送至 ${state.config.baseURL}` : '未配置密钥，课程仅在本机处理。'
  renderRecommendHint()
}

function renderRecommendHint() {
  const rec = state.offlineRecommendation
  const hint = $('offRecHint')
  if (!hint) return
  if (!rec || !rec.modes) {
    hint.textContent = '处理耗时估算：暂无法估算（完成一次处理后将基于本机实测速度估算）'
    return
  }
  const chosen = rec.modes.find(m => m.id === $('offMode').value) || rec.modes[0]
  hint.textContent = `${chosen.name} · 预计耗时：${chosen.estimateLabel} · ${chosen.features}`
}

async function refreshModeRecommendation(extra = {}) {
  try {
    const rec = await api('recommend-mode', extra)
    state.offlineRecommendation = rec
    renderRecommendHint()
  } catch {}
}

function populateCameraSelectors(tracks) {
  state.offlineTracks = tracks || []
  for (const selId of ['offAudioSource', 'offSlideSource']) {
    const sel = $(selId)
    sel.replaceChildren(new Option('自动识别', 'auto'))
    tracks.forEach((tr, i) => {
      const tag = tr.label || `视频 ${i + 1} (${tr.width || '?'}×${tr.height || '?'})`
      sel.add(new Option(tag, tr.key))
    })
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
          t.createdAt ? el('span', {className: 'tag-subtle', text: `发起于 ${formatDateTime(t.createdAt)}`}) : null,
        ]),
        el('div', {className: 'inline-gap'}, actions),
      ]),
      t.status === 'running' ? el('div', {className: 'progress-track mt-8'}, [barFill]) : null,
      t.status === 'running' ? el('p', {className: 'hint-text', text: t.detail || state.status?.progress || `${t.event || '处理中'} (${t.current || 0}/${t.total || 0})`}) : null,
      t.directVideo && t.status !== 'running' ? directSummary(t) : usageLine ? el('p', {className: 'hint-text', text: usageLine}) : null,
      t.directVideo && t.status === 'cancelled' && t.warning ? el('p', {className: 'hint-text', text: t.warning}) : null,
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

  // Dashboard quick browser start (removed)
  if ($('dashBrowserStart')) {
    $('dashBrowserStart').disabled = state.importing || genBusy || (!singleRec && !$('dashBrowserTab')?.value) || isolatedCount > 0
    $('dashBrowserStart').textContent = singleRec ? '停止当前录制' : '开始录制'
  }
  if ($('dashBrowserOpen')) $('dashBrowserOpen').disabled = state.importing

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
function cleanCourseName(raw, file = false) {
  let name = String(raw || '').normalize('NFKC')
  if (file) {
    name = name.split(/[\\/]/).pop().replace(/\.[a-z0-9]{2,5}$/i, '')
      .replace(/(?:19|20)\d{2}[-_.年 ]?[01]\d[-_.月 ]?[0-3]\d日?(?:[T _.-]*[0-2]\d[:_.时-]?[0-5]\d(?:[:_.分-]?[0-5]\d秒?)?)?/g, ' ')
      .replace(/(?:\d{3,4}[x×]\d{3,4}|\d{3,4}p|merged|[48]k)(?![a-z])/gi, ' ')
  }
  if (/[\uFFFD]|锟斤拷|Ã.|Â./.test(name)) return ''
  name = name.replace(/[\\/:*?"<>|\u0000-\u001f\u007f\u200b-\u200f\ufeff_]+/g, ' ')
    .replace(/\s+/g, ' ').trim()
  const site = /^(?:[-—–·. ,【】()[\]\s]|课堂实录|在线学习|(?:视频)?播放器|教学中心|课程页面|云课堂)+|(?:[-—–·. ,【】()[\]\s]|课堂实录|在线学习|(?:视频)?播放器|教学中心|课程页面|云课堂)+$/g
  name = name.replace(site, '')
  return /[\p{L}\p{N}]/u.test(name) ? Array.from(name).slice(0, 80).join('').trim() : ''
}

function matchTemplate(name) {
  const text = name.replace(/\s+/g, '')
  if (/马原|毛概|习概|近代史|思修|思政|马克思|毛泽东|习近平|思想道德|法学|药事管理|管理学|经济学|文学|历史|政治/.test(text)) return 'cram'
  if (/python|大数据|数据结构|算法|机器学习|深度学习|编程|数据分析|java|数据库|操作系统|计算机|人工智能|程序设计|(?:^|[^a-z])c(?:语言|\+\+|#|$|[^a-z])/i.test(text)) return 'coding'
  if (/药理|药化|药剂|药分|生药|生理|病理|解剖|免疫|微生物|生物|生化|有机化学|分析化学|无机化学|天然药物|医学|中药|药物|药学|医药|药代|药动|毒理|药典/.test(text)) return 'pharmacy'
  if (/高数|数学|微积分|线性代数|高等代数|概率论|数理统计|物理|物化|微分方程|力学/.test(text)) return 'math'
  return 'standard'
}

function suggestedTemplate(course) {
  const fallback = state.config?.noteTemplate || 'standard'
  const configured = state.templates.find(t => t.id === fallback)
  const custom = configured ? !configured.builtin : !['standard', 'detailed', 'cram', 'cornell', 'math', 'coding', 'pharmacy'].includes(fallback)
  const match = !course || custom ? 'standard' : matchTemplate(course)
  return {id: match === 'standard' ? fallback : match, matched: match !== 'standard'}
}

function updateCourseTemplate(prefix) {
  const course = $(prefix + 'Course').value.trim()
  const select = $(prefix + 'Template')
  const hint = $(prefix + 'Match')
  if (select.dataset.manual) {
    hint.textContent = '已手动选择模板'
    return
  }
  const {id, matched} = suggestedTemplate(course)
  select.value = id
  const label = state.templates.find(t => t.id === id)?.name
  hint.textContent = matched && label ? '已按课程名自动匹配：' + label + ' 模板' : ''
  const preset = $(prefix + 'Preset')
  if (preset.dataset.manual) return
  const subject = {math: 'math', coding: 'coding', pharmacy: 'biomed', cram: 'general'}[id]
  if (matched && subject) {
    if (preset.dataset.beforeMatch === undefined) preset.dataset.beforeMatch = preset.value
    preset.value = subject
  } else if (preset.dataset.beforeMatch !== undefined) {
    preset.value = preset.dataset.beforeMatch
    delete preset.dataset.beforeMatch
  }
}

function prefill(prefix, value) {
  const input = $(prefix + 'Course')
  if (!input.dataset.manual || !input.value.trim()) {
    input.value = value
    updateCourseTemplate(prefix)
  }
}

function syncCourseNameFromTab(tabId) {
  const tab = state.tabMap.get(tabId)
  const key = JSON.stringify([tabId, tab?.title])
  function apply() {
    const name = state.pageTitle || cleanCourseName(tab?.title)
    if ($('taskCourse')) prefill('task', name)
  }
  if (state.titleKey !== key) {
    state.titleKey = key
    state.pageTitle = ''
    state.nextTitleProbe = 0
  }
  apply()
  if (!tab || Date.now() < state.nextTitleProbe || state.pendingTitle === key) return
  state.pendingTitle = key
  state.nextTitleProbe = Date.now() + 30000
  api('browser-title', {tabId}).then(res => {
    if (state.titleKey !== key) return
    const page = cleanCourseName(res.title)
    state.pageTitle = /^(首页|详情|课程详情|课程列表|视频播放|课程学习|回放|播放|登录)$/.test(page) ? '' : page
    apply()
  }).catch(() => {}).finally(() => {
    if (state.pendingTitle === key) state.pendingTitle = null
  })
}

const timeCitation = /\[(?:视频|课堂|PPT|用户打点|参考课件|课件|OCR)\s+\d{1,3}:\d{2}(?::\d{2})?(?:\s*[·|][^\]\n]+)?\]/

function noteTimelineEntries(nodes) {
  const entries = new Map()
  const pattern = new RegExp(timeCitation.source + '|\\[\\d{1,3}:\\d{2}(?::\\d{2})?\\]', 'g')
  for (const node of nodes) {
    const block = node.parentElement?.closest('p, li, tr, h1, h2, h3, h4, blockquote') || node.parentElement
    for (const [raw] of node.data.matchAll(pattern)) {
      const clock = raw.match(/\d{1,3}:\d{2}(?::\d{2})?/)[0]
      const seconds = clock.split(':').reduce((total, part) => total * 60 + Number(part), 0)
      if (entries.has(seconds)) continue
      const text = withoutTimeCitations(block?.textContent || node.data).replace(/\s+/g, ' ').trim()
      entries.set(seconds, {clock, seconds, block, text: text || '课堂来源'})
    }
  }
  return [...entries.values()].sort((a, b) => a.seconds - b.seconds)
}

function renderNoteTimeline(entries) {
  const list = $('noteTimelineList')
  $('noteTimeline').hidden = !entries.length
  $('noteTimelineCount').textContent = entries.length
  list.replaceChildren()
  for (const entry of entries) {
    list.append(el('button', {
      type: 'button', className: 'timeline-link', title: entry.text.slice(0, 180),
      onClick: () => {
        if (state.currentSession?.media?.available) seekReaderVideo(entry.seconds)
        entry.block?.scrollIntoView({behavior: scrollBehavior(), block: 'center'})
      },
    }, [
      el('span', {className: 'chapter-time', text: entry.clock}),
      el('span', {className: 'timeline-text', text: entry.text.slice(0, 80)}),
    ]))
  }
}

// Hide generated timestamps only in rendered prose. Keep the source Markdown intact.
function withoutTimeCitations(text) {
  const marker = timeCitation
  const run = new RegExp(String.raw`[ \t]*${marker.source}(?:[ \t]*[、,，;；]?[ \t]*${marker.source})*`, 'g')
  return text.replace(run, '')
}

function citationLabel(part) {
  return part.slice(1, -1).split(/[·|]/)[0].trim()
}

function showVoiceWarning(box, message, mode, course = '') {
  box.hidden = !message
  box.replaceChildren()
  if (!message) return
  box.append((course ? '《' + course + '》' : '') + message)
  if (mode === 'fast_text') {
    box.append(el('button', {type: 'button', className: 'btn-secondary btn-sm',
      text: '切换到完整图文模式', onClick: () => {
        navigate('dashboard')
        if (state.dashEntry !== 'cloud_offline' && state.dashEntry !== 'local_mp4') setDashboardEntry('cloud_offline')
        $('offMode').value = 'full_multimedia'
        updateOfflineModeUI()
        $('offMode').focus()
        toast('已切换模式，请确认课程来源后重新开始解析。')
      }}))
  }
}

function setModels(models) {
  state.models = [...new Set((Array.isArray(models) ? models : [])
    .filter(m => typeof m === 'string' && m.trim()).map(m => m.trim()))]
  $('modelSearch').value = ''
  $('modelPicker').hidden = !state.models.length
  renderModels()
  return state.models.length
}

function renderModels() {
  const keyword = $('modelSearch').value.trim().toLowerCase()
  const models = state.models || []
  const visible = models.filter(m => m.toLowerCase().includes(keyword))
  $('modelCount').textContent = '共 ' + models.length + ' 个模型' + (keyword ? ' · 匹配 ' + visible.length + ' 个' : '')
  const list = $('setModelList')
  list.replaceChildren()
  if (!visible.length) list.append('没有匹配的模型，可修改关键词或手动填写 ID。')
  for (const model of visible) {
    list.append(el('button', {type: 'button', text: model, 'aria-pressed': String(model === $('setModel').value.trim()),
      onClick: () => {
        $('setModel').value = model
        syncModelSelection()
      }}))
  }
}

function syncModelSelection() {
  for (const btn of $('setModelList').children) {
    btn.setAttribute('aria-pressed', String(btn.textContent === $('setModel').value.trim()))
  }
}
function renderTabs({tabs, portal, proxyHint}) {
  const previousTab = state.selectedTab
  const list = tabs || []
  state.tabMap = new Map(list.map(t => [t.id, t]))
  if (!state.tabMap.has(state.selectedTab)) {
    state.userPickedTab = false
    state.selectedTab = list[0]?.id || ''
  } else if (!state.userPickedTab && (state.tabMap.get(state.selectedTab)?.rank || 0) < 2 && (list[0]?.rank || 0) >= 2) {
    state.selectedTab = list[0].id
  }
  if (previousTab !== state.selectedTab && $('offTrackSummary')) $('offTrackSummary').textContent = ''
  const hasPlayback = list.some(t => t.rank >= 2)
  const portalMsg = (!hasPlayback && PORTAL_MESSAGES[portal]) || ''
  $('campusProxy').hidden = !proxyHint
  $('campusProxyText').textContent = proxyHint || ''
  const msg = [proxyHint, portalMsg].filter(Boolean).join(' ')
  if ($('taskPortalHint')) {
    $('taskPortalHint').hidden = !msg
    $('taskPortalHint').textContent = msg
  }
  for (const selId of ['taskBrowserTab']) {
    const sel = $(selId)
    if (!sel) continue
    if (document.activeElement === sel && state.tabMap.has(sel.value)) continue
    sel.replaceChildren(new Option(list.length ? '选择已打开的播放页' : '等待打开课程播放页', ''))
    for (const t of list) {
      const suffix = t.rank === 1 ? '（课程列表 · 需点进视频页）' : (list.length > 1 && t.rank >= 2 ? '（录播播放页）' : '')
      sel.add(new Option(t.title + suffix, t.id))
    }
    sel.value = state.selectedTab
  }
  syncCourseNameFromTab(state.selectedTab)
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
async function refreshLibrary(startup = false) {
  const [sessRes, trashRes] = await Promise.all([
    api('library/sessions', {includeDeleted: false, startup}),
    api('library/trash', {}),
  ])
  state.sessions = sessRes.sessions || []
  state.trash = trashRes.sessions || []

  $('navLibCount').hidden = !state.sessions.length
  $('navLibCount').textContent = String(state.sessions.length)
  $('libTrashCount').textContent = String(state.trash.length)

  renderDashboardRecent()
  renderLibraryList()
}

function renderDashboardRecent() {
  const container = $('dashRecentList')
  container.replaceChildren()
  const recent = state.sessions.slice(0, 6)
  if (!recent.length) {
    container.append($('emptyCourses').content.cloneNode(true))
    return
  }
  for (const item of recent) {
    const [stLabel, stCls] = NOTE_STATUS_LABELS[item.note_status] || ['未知', '']
    container.append(el('button', {
      type: 'button', className: 'recent-row',
      onClick: () => openSessionInReader(item.session_id),
    }, [
      el('span', {className: 'recent-row-main'}, [
        el('strong', {text: item.course}),
        el('small', {
          text: [formatDateTime(item.recorded_at), formatDuration(item.duration), item.teacher].filter(Boolean).join(' · '),
        }),
      ]),
      el('span', {className: 'recent-meta'}, [
        ...(item.tags || []).slice(0, 3).map(t => el('span', {className: 'tag-subtle', text: t})),
        el('span', {className: 'badge ' + stCls, text: stLabel}),
      ]),
    ]))
  }
}

function renderLibraryList() {
  const container = $('libSessionList')
  container.replaceChildren()
  const isTrash = state.showingTrash
  $('libListHeading').textContent = isTrash ? '回收站' : '全部课程'
  $('libListDesc').textContent = isTrash
    ? '回收站中的课程尚未删除原始文件，可随时还原；永久删除将不可恢复地清除整节课目录。'
    : '勾选同一门课的多个课次，可合并生成复习总结。'
  $('libTrashToggle').setAttribute('aria-pressed', String(isTrash))
  $('libTrashToggle').querySelector('span').textContent = isTrash ? '返回课程' : '回收站'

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

  const filtering = Boolean(courseFilter || tagFilter.length || startFilter || endFilter || favOnly)
  $('toggleFilters').classList.toggle('filtered', filtering)
  $('libTotalLabel').textContent = `${items.length} 节课程`
  if (!items.length) {
    updateLibraryReviewBar()
    const message = filtering ? '没有匹配的课程，请调整筛选条件。' : isTrash ? '回收站为空。' : '从工作台处理第一节课后，就能在这里查找笔记。'
    container.append(el('p', {className: 'muted-empty', text: message}))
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
        className: 'text-btn btn-sm',
        text: '阅读',
        onClick: () => openSessionInReader(item.session_id),
      }))
      actions.push(el('button', {
        className: 'btn-ghost btn-sm',
        text: '编辑与导出',
        onClick: () => openSessionInEditor(item.session_id),
      }))
      actions.push(el('button', {
        className: 'btn-ghost btn-sm',
        text: '课程信息',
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
      'aria-pressed': String(Boolean(item.favorite)),
      'aria-label': '收藏' + item.course,
      title: item.favorite ? '取消收藏' : '收藏',
      onClick: async () => {
        try {
          await api('library/metadata', {sessionId: item.session_id, favorite: !item.favorite})
          await refreshLibrary()
        } catch (err) { toast(err, 'error') }
      },
    }, [svgIcon('ic-star')]) : null

    const canSelectForReview = !isTrash && item.source_type !== 'course_review'
    const selectCb = canSelectForReview ? el('input', {
      type: 'checkbox',
      className: 'lib-select-cb',
      'aria-label': '合并复习，' + item.course,
      title: '勾选以合并生成期末复习总结',
      checked: state.selectedSessionIds.has(item.session_id),
      onMousedown: e => e.preventDefault(),
      onChange: e => {
        if (e.target.checked) state.selectedSessionIds.add(item.session_id)
        else state.selectedSessionIds.delete(item.session_id)
        updateLibraryReviewBar()
      },
    }) : null

    container.append(el('div', {className: 'session-row'}, [
      el('div', {className: 'session-select'}, [selectCb, starBtn]),
      el('div', {className: 'session-info'}, [
        el('div', {className: 'inline-gap'}, [
          el(isTrash ? 'strong' : 'button', {
            className: 'session-title-link',
            text: item.course,
            onClick: () => !isTrash && openSessionInReader(item.session_id),
          }),
          el('span', {className: `badge ${stCls}`, text: stLabel}),
          item.source_type === 'course_review' ? el('span', {className: 'badge accent', text: '期末复习'}) : null,
          item.missing_files ? el('span', {className: 'badge err', text: '文件缺失'}) : null,
        ]),
        el('div', {className: 'session-sub'}, metaParts.map(p => el('span', {text: p}))),
      ]),
      el('div', {className: 'tag-list'}, (item.tags || []).map(t => el('span', {className: 'tag-subtle', text: t}))),
      el('div', {className: 'session-actions'}, actions),
    ]))
  }
  updateLibraryReviewBar()
}

function updateLibraryReviewBar() {
  const bar = $('libReviewBar')
  if (!bar) return
  if (state.showingTrash) {
    bar.hidden = true
    return
  }
  const validIds = new Set(state.sessions.filter(s => s.source_type !== 'course_review').map(s => s.session_id))
  for (const id of [...state.selectedSessionIds]) {
    if (!validIds.has(id)) state.selectedSessionIds.delete(id)
  }
  const count = state.selectedSessionIds.size
  const wasHidden = bar.hidden
  bar.hidden = count === 0
  if ($('libReviewCountText')) $('libReviewCountText').textContent = `已勾选 ${count} 节课次`
  if (wasHidden && !bar.hidden && window.scrollY > 0) {
    window.scrollBy(0, bar.offsetHeight)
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
      const snippetEl = el('span', {className: 'hit-snippet'})
      appendHighlightedText(snippetEl, hit.snippet || '', query)
      box.append(el('button', {
        className: 'hit-card',
        onClick: () => openSessionInReader(hit.sessionId, {highlightTime: hit.timestamp, highlightField: hit.field}),
      }, [
        el('span', {className: 'inline-gap'}, [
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
    navigate('reader', options)
  } catch (err) { toast(err, 'error') }
}

async function openSessionInEditor(sessionId) {
  try {
    await openSessionData(sessionId)
    navigate('editor')
  } catch (err) { toast(err, 'error') }
}

function setReaderLayout(toc, inspector, persist = true) {
  if (state.view === 'reader' && (toc || inspector)) {
    const controls = qs('.reader-layout-controls')
    if (controls.getBoundingClientRect().bottom > window.innerHeight * 0.4) {
      window.scrollBy(0, controls.getBoundingClientRect().top - qs('.topbar').offsetHeight)
    }
  }
  $('readerTocPanel').hidden = !toc
  $('readerInspector').hidden = !inspector
  for (const [id, visible, label] of [
    ['toggleReaderToc', toc, '目录'],
    ['toggleReaderInspector', inspector, '资料栏'],
  ]) {
    $(id).textContent = (visible ? '收起' : '展开') + label
    $(id).setAttribute('aria-expanded', String(visible))
  }
  const compact = window.matchMedia('(max-width: 1180px)').matches
  $('toggleReaderFocus').textContent = toc || inspector ? '只看笔记' : (compact ? '显示目录' : '展开两侧')
  if (persist) {
    try { localStorage.setItem('ld_reader_layout', JSON.stringify({toc, inspector})) } catch {}
  }
}

function bindReaderLayout() {
  const timeline = $('noteTimeline')
  try { timeline.open = localStorage.getItem('ld_note_timeline') !== 'closed' } catch {}
  timeline.addEventListener('toggle', () => {
    try { localStorage.setItem('ld_note_timeline', timeline.open ? 'open' : 'closed') } catch {}
  })
  let saved
  try { saved = JSON.parse(localStorage.getItem('ld_reader_layout')) } catch {}
  const narrow = window.matchMedia('(max-width: 1180px)')
  const restore = () => setReaderLayout(!narrow.matches && (saved?.toc ?? true), !narrow.matches && (saved?.inspector ?? false), false)
  restore()
  narrow.addEventListener('change', restore)
  $('readerTocPanel').addEventListener('click', event => {
    if (narrow.matches && event.target.closest('.toc-link, .timeline-link, .chapter-item')) choose(false, false)
  })
  function choose(toc, inspector) {
    if (narrow.matches) {
      // Drawers share one slot on small screens.
      if (toc && inspector) {
        toc = $('readerTocPanel').hidden
        inspector = !toc
      }
      setReaderLayout(toc, inspector, false)
      return
    }
    saved = {toc, inspector}
    setReaderLayout(toc, inspector)
  }
  $('toggleReaderToc').addEventListener('click', () =>
    choose($('readerTocPanel').hidden, !$('readerInspector').hidden))
  $('toggleReaderInspector').addEventListener('click', () =>
    choose(!$('readerTocPanel').hidden, $('readerInspector').hidden))
  $('toggleReaderFocus').addEventListener('click', () => {
    const expand = $('readerTocPanel').hidden && $('readerInspector').hidden
    choose(expand, expand && !narrow.matches)
  })
}

let readerHeadings = [], readerLinks = [], activeHeading = -1
let readerFrame = 0
let playerOffset = {x: 0, y: 0}

function centerReaderSource(item) {
  const pane = item.closest('.inspector-pane')
  pane.scrollTop += item.getBoundingClientRect().top - pane.getBoundingClientRect().top
    - (pane.clientHeight - item.offsetHeight) / 2
}

function minimizeReader(value) {
  $('readerVideoDock').classList.toggle('minimized', value)
  $('readerMinimize').textContent = value ? '展开' : '最小化'
}

function setFloating(value) {
  const dock = $('readerVideoDock')
  const slot = $('readerVideoSlot')
  // Keep the reading position when a playing dock leaves the document flow.
  const before = slot.getBoundingClientRect()
  state.readerFloating = value
  dock.classList.toggle('floating', value)
  $('readerSplitToggleBtn').setAttribute('aria-pressed', String(value))
  $('readerSplitToggleBtn').textContent = value ? '回到原位' : '悬浮小窗'
  $('readerSplitToggleBtn').title = value ? '回到顶部停靠' : '切换为悬浮小窗'
  minimizeReader(false)
  if (value && before.bottom <= qs('.topbar').offsetHeight && before.height) {
    window.scrollBy(0, slot.getBoundingClientRect().top - before.bottom)
  }
  scheduleReaderUpdate()
}

function closeReaderVideo() {
  state.readerVideoOpen = false
  $('readerVideo').pause()
  $('readerVideoDock').hidden = true
  $('readerToggleVideoBtn').setAttribute('aria-expanded', 'false')
  setFloating(false)
}

function placePlayer() {
  const dock = $('readerVideoDock')
  const shell = $('readerShell')
  const narrow = window.matchMedia('(max-width: 760px)').matches
  const drawer = $('readerInspector')
  const inset = !drawer.hidden && !narrow ? drawer.offsetWidth + 12 : 0
  shell.style.setProperty('--drawer-width', inset + 'px')
  const floating = state.readerFloating && !dock.hidden
  const height = floating ? dock.offsetHeight : 0
  shell.style.setProperty('--mini-height', height + 'px')
  // Reserve the default docking area. Explicit dragging still allows free placement.
  const tocWidth = window.innerWidth > 1180 && !$('readerTocPanel').hidden ? 272 : 0
  const room = Math.min(1440, document.documentElement.clientWidth) - inset - tocWidth - 64
  const atHome = !playerOffset.x && !playerOffset.y
  const beside = floating && atHome && room >= dock.offsetWidth + 420
  shell.dataset.playerLayout = !floating || !atHome ? '' : beside ? 'side' : 'bottom'
  shell.style.setProperty('--player-space', (beside ? dock.offsetWidth : 0) + 'px')
  if (!floating) return
  const maxX = document.documentElement.clientWidth - inset - dock.offsetWidth - 24
  const tocOverlay = window.matchMedia('(max-width: 1180px)').matches && !$('readerTocPanel').hidden
  const maxY = (narrow && !drawer.hidden) || tocOverlay ? 0 : window.innerHeight - height - 188
  dock.style.right = (12 + inset + Math.max(0, Math.min(maxX, playerOffset.x))) + 'px'
  dock.style.bottom = (60 + Math.max(0, Math.min(maxY, playerOffset.y))) + 'px'
}

function scheduleReaderUpdate() {
  if (readerFrame) return
  readerFrame = requestAnimationFrame(() => {
    readerFrame = 0
    if (state.view !== 'reader' || $('readerShell').hidden) return
    const video = $('readerVideo')
    if (state.readerVideoOpen && !state.readerFloating && !video.paused &&
        $('readerVideoSlot').getBoundingClientRect().bottom <= qs('.topbar').offsetHeight) setFloating(true)
    $('readerTop').hidden = window.scrollY <= 320
    // Keep the drawer below both navigation rows, including before they stick.
    const controls = qs('.reader-layout-controls').getBoundingClientRect()
    $('readerShell').style.setProperty('--drawer-top', Math.ceil(controls.bottom + 8) + 'px')
    placePlayer()
    const paper = $('readerPaper').getBoundingClientRect()
    const start = controls.height + qs('.topbar').offsetHeight
    const reserved = $('readerShell').dataset.playerLayout === 'bottom' ? $('readerVideoDock').offsetHeight + 68 : 0
    const distance = Math.max(1, paper.height - window.innerHeight + start + reserved)
    const progress = Math.max(0, Math.min(1, (start - paper.top) / distance))
    $('readerProgress').value = $('readerTocProgress').value = progress * 100
    let lo = 0, hi = readerHeadings.length
    while (lo < hi) {
      const mid = (lo + hi) >> 1
      if (readerHeadings[mid].getBoundingClientRect().top <= start + 24 || progress === 1) lo = mid + 1
      else hi = mid
    }
    const index = readerHeadings.length ? Math.max(0, lo - 1) : -1
    if (index === activeHeading && index >= 0) return
    readerLinks[activeHeading]?.removeAttribute('aria-current')
    activeHeading = index
    const link = readerLinks[index]
    $('readerSection').textContent = link?.textContent || ''
    if (!link) return
    link.setAttribute('aria-current', 'location')
    const toc = $('readerTocPanel')
    const rect = link.getBoundingClientRect(), bounds = toc.getBoundingClientRect()
    if (!toc.hidden && (rect.top < bounds.top || rect.bottom > bounds.bottom) && window.scrollY > 320) {
      toc.scrollTop += rect.top - bounds.top - bounds.height / 2
    }
  })
}

function scrollBehavior() {
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'
}

function bindReaderViewport() {
  const dock = $('readerVideoDock'), video = $('readerVideo')
  const more = $('readerMore')
  document.addEventListener('click', e => {
    if (!more.contains(e.target) || e.target.closest('button')) more.open = false
  })
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape' || state.view !== 'reader' || qs('dialog[open]')) return
    if (more.open) more.open = false
    else setReaderLayout(!$('readerTocPanel').hidden && !window.matchMedia('(max-width: 1180px)').matches, false, false)
  })
  window.addEventListener('scroll', scheduleReaderUpdate, {passive: true})
  window.addEventListener('resize', scheduleReaderUpdate)
  const observer = new ResizeObserver(scheduleReaderUpdate)
  for (const id of ['readerVideoDock', 'readerPaper', 'readerInspector', 'readerTocPanel']) observer.observe($(id))
  $('readerTop').onclick = () => window.scrollTo({top: 0, behavior: scrollBehavior()})
  $('readerPlay').onclick = () => video.paused ? video.play().catch(() => toast('无法播放当前媒体', 'warning')) : video.pause()
  for (const event of ['play', 'pause']) video.addEventListener(event, () => {
    $('readerPlay').textContent = video.paused ? '播放' : '暂停'
    scheduleReaderUpdate()
  })
  $('readerPip').onclick = async () => {
    try {
      if (document.pictureInPictureElement === video) await document.exitPictureInPicture()
      else await video.requestPictureInPicture()
    } catch { toast('当前视频暂时无法使用画中画', 'warning') }
  }
  video.addEventListener('enterpictureinpicture', () => $('readerPip').textContent = '退出画中画')
  video.addEventListener('leavepictureinpicture', () => $('readerPip').textContent = '画中画')
  $('readerMinimize').onclick = () => minimizeReader(!dock.classList.contains('minimized'))
  $('readerSize').onclick = () => {
    $('readerSize').textContent = dock.classList.toggle('medium') ? '小窗' : '中窗'
  }
  try {
    const saved = JSON.parse(localStorage.getItem('ld_mini_offset'))
    if (Number.isFinite(saved?.x) && Number.isFinite(saved?.y)) playerOffset = saved
  } catch {}
  const grip = $('readerGrip')
  let drag
  grip.ondblclick = () => {
    playerOffset = {x: 0, y: 0}
    try { localStorage.removeItem('ld_mini_offset') } catch {}
    scheduleReaderUpdate()
  }
  grip.onpointerdown = e => {
    if (e.button !== 0) return
    grip.setPointerCapture(e.pointerId)
    drag = {x: e.clientX + parseFloat(dock.style.right) - 12 - parseFloat($('readerShell').style.getPropertyValue('--drawer-width')),
      y: e.clientY + parseFloat(dock.style.bottom) - 60}
  }
  grip.onpointermove = e => {
    if (!drag || !grip.hasPointerCapture(e.pointerId)) return
    playerOffset = {x: Math.max(0, drag.x - e.clientX), y: Math.max(0, drag.y - e.clientY)}
    placePlayer()
  }
  grip.onlostpointercapture = () => {
    drag = null
    try { localStorage.setItem('ld_mini_offset', JSON.stringify(playerOffset)) } catch {}
  }
}

function renderReader(options = {}) {
  const s = state.currentSession
  if (!s) {
    $('readerVoiceWarning').hidden = true
    $('readerEmpty').hidden = false
    $('readerShell').hidden = true
    return
  }
  if ($('readerShell').dataset.sid !== s.session_id) {
    $('readerShell').dataset.sid = s.session_id
    setFloating(false)
    $('readerMore').open = false
    if (state.view === 'reader') window.scrollTo(0, 0)
  }
  $('readerEmpty').hidden = true
  $('readerShell').hidden = false

  showVoiceWarning($('readerVoiceWarning'), s.voiceWarning, s.processingMode)
  $('readerTitle').textContent = s.course
  $('readerFavBtn').classList.toggle('starred', Boolean(s.favorite))
  $('readerFavBtn').setAttribute('aria-pressed', String(Boolean(s.favorite)))

  const meta = $('readerMeta')
  meta.replaceChildren()
  const bits = [
    formatDateTime(s.recorded_at),
    `时长 ${formatDuration(s.duration)}`,
    s.semester, s.teacher, s.week, s.section,
    s.note_version ? `版本 v${s.note_version}` : null,
  ].filter(Boolean)
  meta.append(el('span', {text: bits.join(' · ')}))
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
  const remainingWarning = (note?.warning || '').replace(s.voiceWarning || '', '').trim()
  if (remainingWarning) {
    warnBox.hidden = false
    warnBox.textContent = remainingWarning
  } else {
    warnBox.hidden = true
  }

  // Main prose & Chapters
  state.editingChapters = false
  renderReaderChapters(s)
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
          onClick: () => h.scrollIntoView({behavior: scrollBehavior(), block: 'start'}),
        }))
      })
    }
  } else {
    renderNoteTimeline([])
    prose.replaceChildren(
      el('h2', {text: '还没有课堂笔记'}),
      el('p', {
        text: s.transcriptAligned?.length
          ? '逐字稿可在资料栏查看，也可导出为 SRT 或 WebVTT 字幕。选择模型后即可生成笔记。'
          : '本节课已保留本地录音与板书截图。点击右上角“生成笔记”将先进行本机 CPU 中文转写，再整理为结构化笔记。',
      }),
    )
  }

  // Right Inspector: Transcript
  renderReaderTranscript(s, options.highlightTime)
  // Right Inspector: Slides
  renderReaderSlides(s)
  // Right Inspector: Emphasis
  renderReaderEmphasis(s)
  // Right Inspector: Reference & Attached Courseware
  renderReaderCourseware(s)
  $('readerReferenceBox').textContent = s.referenceText || '暂无课件/OCR 补充文字。可上传参考课件（PDF/PPTX/TXT/MD）或在“编辑 · 版本 · 导出 → 课件/OCR 补充文本”中维护。'
  // Right Inspector: Filter report
  renderReaderFilterReport(s)
  // Local Video Player Dock
  renderReaderVideoPlayer(s)
  readerHeadings = qsa('h1[id], h2[id], h3[id]', prose)
  readerLinks = qsa('.toc-link', toc)
  activeHeading = -1
  scheduleReaderUpdate()

  if (options.highlightField === 'transcript' || options.highlightTime != null) {
    activateInspectorTab('transcript')
  } else if (options.highlightField === 'ocr') {
    activateInspectorTab('reference')
  }
}

function formatChapterClock(sec) {
  const total = Math.max(0, Math.round(Number(sec || 0)))
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const s = total % 60
  const pad = n => String(n).padStart(2, '0')
  return h > 0 ? `${pad(h)}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`
}

function renderReaderChapters(s) {
  const list = $('readerChaptersList')
  const editor = $('readerChaptersEditor')
  const metaEl = $('readerChaptersMeta')
  if (!list || !editor) return
  const chapters = s.chapters || []
  const srcMap = {ai: 'AI 划分', rules: '本地规则', manual: '手动编辑', none: '暂无章节'}
  const src = s.chaptersMeta?.source || (chapters.length ? 'rules' : 'none')
  if (metaEl) metaEl.textContent = chapters.length ? `${chapters.length} 个章节 · ${srcMap[src] || src}` : '暂无章节，可点击“重划”或“编辑”'
  editor.hidden = !state.editingChapters
  list.hidden = Boolean(state.editingChapters)
  if (state.editingChapters) {
    renderChaptersEditorRows(chapters)
    return
  }
  list.replaceChildren()
  if (!chapters.length) {
    list.append(el('small', {className: 'hint-inline', text: '无可用章节'}))
    return
  }
  for (const ch of chapters) {
    const btn = el('button', {
      className: 'chapter-item',
      type: 'button',
      onClick: () => jumpToChapter(ch),
    }, [
      el('span', {className: 'chapter-time', text: formatChapterClock(ch.startTime)}),
      el('span', {className: 'chapter-title', text: ch.title || '未命名章节'}),
    ])
    btn.dataset.startTime = String(Number(ch.startTime || 0))
    list.append(btn)
  }
}

function renderChaptersEditorRows(chapters) {
  const rows = $('readerChaptersEditRows')
  if (!rows) return
  rows.replaceChildren()
  const items = chapters.length ? chapters : [{startTime: 0, title: '课程开始'}]
  for (const ch of items) {
    rows.append(createChapterEditRow(formatChapterClock(ch.startTime || 0), ch.title || ''))
  }
}

function createChapterEditRow(clockText = '00:00', titleText = '') {
  const row = el('div', {className: 'chapter-edit-row'})
  const timeInput = el('input', {className: 'input-sm chapter-edit-time', value: clockText, placeholder: '00:00'})
  const titleInput = el('input', {className: 'input-sm chapter-edit-title', value: titleText, placeholder: '章节标题', maxlength: '40'})
  const delBtn = el('button', {
    className: 'btn-ghost btn-xs',
    type: 'button',
    text: '×',
    title: '删除此章节',
    onClick: () => row.remove(),
  })
  row.append(timeInput, titleInput, delBtn)
  return row
}

function jumpToChapter(ch) {
  const s = state.currentSession
  if (!s || !ch) return
  const t = Number(ch.startTime || 0)
  // 1. Seek local audio/video player if available
  if (s.media?.available) {
    seekReaderVideo(t)
  }
  // 2. Highlight nearest transcript line
  const lines = qsa('.tr-line', $('readerTranscriptList'))
  let bestLine = null
  let bestDiff = Infinity
  for (const line of lines) {
    const lt = Number(line.dataset.origTime || line.dataset.recordedTime || NaN)
    if (Number.isFinite(lt)) {
      const diff = Math.abs(lt - t)
      if (diff < bestDiff) { bestDiff = diff; bestLine = line }
    }
  }
  if (bestLine) {
    lines.forEach(l => l.classList.remove('playing-now'))
    bestLine.classList.add('playing-now')
    bestLine.scrollIntoView({behavior: scrollBehavior(), block: 'nearest'})
  }
  // 3. Scroll matching heading in note reader
  const prose = $('readerProse')
  const headings = qsa('h1, h2, h3', prose)
  const targetKeys = [ch.heading, ch.title].filter(Boolean).map(x => String(x).trim().toLowerCase())
  let matchedHeading = null
  for (const key of targetKeys) {
    matchedHeading = headings.find(h => h.textContent.trim().toLowerCase().includes(key) || key.includes(h.textContent.trim().toLowerCase()))
    if (matchedHeading) break
  }
  if (matchedHeading) {
    matchedHeading.scrollIntoView({behavior: scrollBehavior(), block: 'start'})
  }
  // Mark active chapter button
  for (const item of qsa('.chapter-item', $('readerChaptersList'))) {
    item.classList.toggle('active', Math.abs(Number(item.dataset.startTime) - t) < 0.05)
  }
}

function renderReaderVideoPlayer(s) {
  const media = s.media || {}
  const isAudio = media.mediaType === 'audio'
  const toggleBtn = $('readerToggleVideoBtn')
  const dock = $('readerVideoDock')
  const video = $('readerVideo')
  const wrap = $('readerVideoPlayerWrap')
  const missingBox = $('readerVideoMissingBox')
  toggleBtn.hidden = false
  toggleBtn.setAttribute('aria-expanded', String(Boolean(state.readerVideoOpen)))
  toggleBtn.querySelector('span').textContent = media.available ? (isAudio ? '音频联动' : '视频联动') : '关联本地媒体'
  wrap.classList.toggle('audio-only', Boolean(isAudio))
  const playable = Boolean(media.available && media.streamUrl)
  $('readerSplitToggleBtn').hidden = $('readerPlay').hidden = $('readerVideoRate').parentElement.hidden = !playable
  $('readerPip').hidden = !playable || isAudio || !document.pictureInPictureEnabled || !video.requestPictureInPicture
  if (!playable) setFloating(false)

  if (playable) {
    wrap.hidden = false
    missingBox.hidden = true
    $('readerVideoTitle').textContent = `${isAudio ? '本地音频' : '本地视频'}：${media.fileName || s.course}`
    if (video.dataset.sid !== s.session_id || video.getAttribute('src') !== media.streamUrl) {
      delete video.dataset.pendingSeek
      $('readerSyncedSlideBadge').hidden = true
      $('readerVideoClock').textContent = '00:00 / ' + formatDuration(s.duration || 0)
      video.dataset.sid = s.session_id
      video.src = media.streamUrl
      const savedPos = Number(localStorage.getItem(`ld_pos_${s.session_id}`)) || Number(media.lastPositionSec || 0)
      video.onloadedmetadata = () => {
        video.playbackRate = Number($('readerVideoRate').value) || 1
        if (video.dataset.pendingSeek != null) {
          video.currentTime = Number(video.dataset.pendingSeek)
          delete video.dataset.pendingSeek
        } else if (savedPos > 1 && savedPos < (video.duration || 1e9) - 1) {
          video.currentTime = savedPos
        }
        $('readerVideoClock').textContent = `${formatDuration(video.currentTime || 0)} / ${formatDuration(video.duration || s.duration || 0)}`
      }
    }
    dock.hidden = !state.readerVideoOpen
  } else {
    $('readerSyncedSlideBadge').hidden = true
    $('readerVideoClock').textContent = ''
    video.onloadedmetadata = null
    video.pause()
    video.removeAttribute('src')
    video.dataset.sid = ''
    wrap.hidden = true
    missingBox.hidden = false
    $('readerVideoMissingText').textContent = media.missing
      ? `原关联媒体（${media.fileName || '本地音视频'}）已被移动或删除；笔记、逐字稿与 PPT 仍可正常阅读。您可在此重新关联本地音视频：`
      : '当前课程尚未关联本地音视频文件；笔记与逐字稿可正常阅读。如需联动回看/回听，可关联本机音视频：'
    dock.hidden = !state.readerVideoOpen
  }
}

function seekReaderVideo(seconds) {
  const s = state.currentSession
  if (!s || seconds == null || !Number.isFinite(seconds)) return
  const media = s.media || {}
  if (!media.available || !media.streamUrl) return
  state.readerVideoOpen = true
  if (!state.readerFloating && $('readerVideoSlot').getBoundingClientRect().top < qs('.topbar').offsetHeight) setFloating(true)
  $('readerVideoDock').hidden = false
  minimizeReader(false)
  scheduleReaderUpdate()
  const video = $('readerVideo')
  const target = Math.max(0, Number(seconds))
  if (video.readyState) video.currentTime = target
  else video.dataset.pendingSeek = String(target)
  video.play().catch(() => {})
}

function syncReaderWithVideoTime(curSec) {
  const s = state.currentSession
  if (!s) return
  const video = $('readerVideo')
  $('readerVideoClock').textContent = `${formatDuration(curSec)} / ${formatDuration(video.duration || s.duration || 0)}`

  // Highlight active transcript line
  const lines = qsa('.tr-line', $('readerTranscriptList'))
  let activeLine = null
  for (const line of lines) {
    const t = Number(line.dataset.origTime || line.dataset.recordedTime || NaN)
    if (Number.isFinite(t) && t <= curSec + 0.5) activeLine = line
    line.classList.remove('playing-now')
  }
  if (activeLine) activeLine.classList.add('playing-now')

  // Highlight active PPT slide
  const cards = qsa('.slide-card', $('readerSlidesList'))
  let activeCard = null
  for (const card of cards) {
    const t = Number(card.dataset.origTime || card.dataset.recordedTime || NaN)
    if (Number.isFinite(t) && t <= curSec + 0.5) activeCard = card
    card.classList.remove('playing-now')
  }
  const badge = $('readerSyncedSlideBadge')
  if (activeCard) {
    activeCard.classList.add('playing-now')
    badge.hidden = false
    badge.textContent = `当前 PPT 第 ${activeCard.dataset.page || '?'} 页`
  } else {
    badge.hidden = true
  }

  // Highlight active chapter in TOC
  const chItems = qsa('.chapter-item', $('readerChaptersList'))
  let activeCh = null
  for (const item of chItems) {
    const ct = Number(item.dataset.startTime || NaN)
    if (Number.isFinite(ct) && ct <= curSec + 0.5) activeCh = item
    item.classList.remove('active')
  }
  if (activeCh) activeCh.classList.add('active')

  // Persist position periodically
  try { localStorage.setItem(`ld_pos_${s.session_id}`, String(Math.floor(curSec))) } catch {}
  const now = Date.now()
  if (now - state.lastSavedPosAt > 5000) {
    state.lastSavedPosAt = now
    api('session/media-position', {sessionId: s.session_id, positionSec: curSec}).catch(() => {})
  }
}

function renderReaderFilterReport(s) {
  const list = $('readerFilterList')
  const summary = $('readerFilterSummary')
  const btnAll = $('readerRestoreAllFilterBtn')
  if (!list) return
  list.replaceChildren()
  const report = s.filterReport
  const segs = report?.segments || []
  if (!segs.length) {
    summary.textContent = report && report.enabled === false ? '本课已关闭智能过滤' : '未跳过任何无效片段'
    btnAll.hidden = true
    list.append(el('p', {className: 'muted-empty', text: '没有被跳过的片段（原始视频与时间轴始终完整保留）。'}))
    return
  }
  const activeSkipped = segs.filter(x => !x.restored)
  summary.textContent = `共识别 ${segs.length} 段（未恢复 ${activeSkipped.length} 段，原始视频未改动）`
  btnAll.hidden = activeSkipped.length === 0
  for (const seg of segs) {
    list.append(el('div', {className: 'tr-line'}, [
      el('div', {className: 'inline-bar'}, [
        el('strong', {text: `${seg.label || seg.kind} · ${formatDuration(seg.start)} - ${formatDuration(seg.end)}`}),
        seg.restored
          ? el('span', {className: 'badge ok ml-auto', text: '已恢复'})
          : el('button', {
              className: 'btn-secondary btn-sm ml-auto',
              text: '恢复此段',
              onClick: async () => {
                try {
                  await api('session/filter-restore', {sessionId: s.session_id, segmentId: seg.id})
                  toast('已恢复该片段', 'success')
                  await openSessionData(s.session_id)
                  renderReader()
                } catch (err) { toast(err, 'error') }
              },
            }),
      ]),
      el('small', {className: 'hint-inline', text: seg.reason || ''}),
    ]))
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
    const jumpSec = orig != null ? orig : rec
    const row = el('button', {
      className: `tr-line ${isMatch ? 'highlight' : ''}`,
      dataset: {
        sourceId: seg.id || '',
        recordedTime: rec != null ? String(rec) : '',
        origTime: orig != null ? String(orig) : '',
      },
      onClick: () => { if (jumpSec != null) seekReaderVideo(jumpSec) },
    }, [
      el('span', {className: 'tr-stamps'}, [
        rec != null ? el('span', {text: `录制 ${formatDuration(rec)}`}) : null,
        orig != null && orig !== rec ? el('span', {className: 'tr-orig', text: `原视频 ${formatDuration(orig)}`}) : null,
      ]),
      el('span', {text: seg.text}),
    ])
    if (isMatch && !targetEl) targetEl = row
    list.append(row)
  }
  if (targetEl) targetEl.scrollIntoView({behavior: scrollBehavior(), block: 'center'})
}

function renderReaderSlides(s) {
  const list = $('readerSlidesList')
  list.replaceChildren()
  const noteFrames = s.note?.frames || []
  const rawBoards = s.rawBoards || []
  const frames = noteFrames.length ? noteFrames : rawBoards
  if (!frames.length) {
    list.append(el('p', {className: 'muted-empty', text: '暂无 PPT 关键帧（使用“完整图文模式”或录制模式后将在此展示）。'}))
    return
  }
  frames.forEach((frame, idx) => {
    const recSec = (frame.timestampMs || 0) / 1000
    const origSec = frame.original_video_time != null ? frame.original_video_time : recSec
    const capText = `PPT 第 ${frame.page_number || idx + 1} 页 · ${formatDuration(origSec)}`
    const src = frame.jpegBase64 ? ('data:image/jpeg;base64,' + frame.jpegBase64) : frame.url
    const card = el('div', {
      className: 'slide-card',
      dataset: {
        sourceId: frame.id || '',
        page: String(frame.page_number || idx + 1),
        recordedTime: String(recSec),
        origTime: String(origSec),
      },
      onClick: () => {
        if (s.media?.available) seekReaderVideo(origSec)
        else openLightbox(src, capText)
      },
    }, [
      el('img', {src, alt: capText, loading: 'lazy'}),
      el('div', {className: 'slide-caption'}, [
        el('span', {text: `第 ${frame.page_number || idx + 1} 页`}),
        el('span', {text: formatDuration(origSec)}),
        el('button', {
          className: 'text-btn',
          text: '大图',
          onClick: e => { e.stopPropagation(); openLightbox(src, capText) },
        }),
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
  // Reveal linked search results without changing the saved layout.
  if ($('readerInspector').hidden) {
    const keepToc = !$('readerTocPanel').hidden && !window.matchMedia('(max-width: 1180px)').matches
    setReaderLayout(keepToc, true, false)
  }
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
    centerReaderSource(best)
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
      centerReaderSource(target)
      const ts = Number(target.dataset.origTime || target.dataset.recordedTime || NaN)
      if (Number.isFinite(ts)) seekReaderVideo(ts)
    }
    return
  }
  if (left.startsWith('课件') || left.startsWith('参考课件') || left.startsWith('OCR')) {
    activateInspectorTab('reference')
    return
  }
  if (left.startsWith('视频')) {
    const clockMatch = left.match(/(?:(\d+):)?(\d{1,3}):(\d{2})/)
    if (clockMatch) {
      const sec = (Number(clockMatch[1] || 0) * 3600) + Number(clockMatch[2]) * 60 + Number(clockMatch[3])
      seekReaderVideo(sec)
    }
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
  if (sec != null) seekReaderVideo(sec)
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
  renderEditorCoursewareSummary(s)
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
    const estNote = res.meta?.estimatedAlignment ? '（含估算对齐）' : ''
    toast(`导出完成：${res.fileName}${estNote}`, 'success')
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
    let mathCss = await fetch('/math.css').then(r => { if (!r.ok) throw new Error('无法读取公式样式'); return r.text() })
    await Promise.all([...mathCss.matchAll(/url\((\/math-fonts\/[\w-]+\.woff2)\)/g)].map(async ([source, path]) => {
      const response = await fetch(path)
      if (!response.ok) throw new Error('无法读取公式字体')
      const bytes = new Uint8Array(await response.arrayBuffer())
      mathCss = mathCss.replace(source, 'url(data:font/woff2;base64,' + btoa(String.fromCharCode(...bytes)) + ')')
    }))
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
  editProfile(profileById(state.config.activeProfileId))
  $('setNoteTemplate').value = state.config.noteTemplate || 'standard'
  $('setChunkStrategy').value = state.config.chunkStrategy || 'hybrid'
  $('setNoteRequirements').value = state.config.noteRequirements || ''

  $('prefNotifications').checked = Boolean(state.preferences.notificationsEnabled)
  $('prefTheme').value = state.preferences.theme || 'system'

  renderTemplatesManager()
  renderPriceTable()
  renderWeeklySchedule()
  if (state.modelStatus) renderLocalModels(state.modelStatus)
  if (state.status?.storage) renderStorageStats(state.status.storage)
}

function renderWeeklySchedule() {
  const box = $('scheduleList')
  if (!box) return
  const rules = state.config?.weeklySchedule || []
  box.replaceChildren()
  if (!rules.length) {
    box.append(el('p', {className: 'hint-text', text: '暂未配置每周课表规则。添加后可在导入本地视频或录课时按星期与节次/时间自动填入课程名。'}))
    return
  }
  rules.forEach((rule, idx) => {
    const timeText = rule.startTime && rule.endTime ? ` ${rule.startTime}-${rule.endTime}` : ''
    const secText = rule.section ? ` · ${rule.section}` : ''
    const tplName = rule.templateId ? (state.templates.find(t => t.id === rule.templateId)?.name || rule.templateId) : '按课程名匹配'
    box.append(el('div', {className: 'schedule-row'}, [
      el('span', {text: `${rule.weekdayLabel || `星期${rule.weekday}`}${secText}${timeText} → 《${rule.course}》（${tplName}）`}),
      el('button', {
        type: 'button',
        className: 'btn-ghost btn-sm',
        text: '删除',
        onClick: async () => {
          const next = rules.filter((_, i) => i !== idx)
          await saveWeeklySchedule(next)
        },
      }),
    ]))
  })
}

async function saveWeeklySchedule(nextRules) {
  try {
    const res = await api('settings', {
      weeklySchedule: nextRules,
    })
    applyInitPayload(res)
    renderWeeklySchedule()
    toast('每周课表规则已保存', 'success')
  } catch (err) { toast(err, 'error') }
}

async function applyScheduleMatch(text, timestampMs = null) {
  try {
    const res = await api('schedule-match', {text: String(text || ''), timestampMs})
    state.matchedLessonMeta = res
    if (res.matched && res.course) {
      prefill('off', res.course)
      if (res.templateId && !$('offTemplate').dataset.manual) {
        $('offTemplate').value = res.templateId
      }
      const hintParts = [res.weekdayLabel, res.section].filter(Boolean).join(' ')
      if ($('offMatch')) {
        $('offMatch').textContent = `已按每周课表匹配（${hintParts}）：${res.course}`
      }
    }
    return res
  } catch {
    return null
  }
}

function renderDpapiBanner(profile) {
  const ks = profile?.baseURL === state.config.baseURL ? state.keyStatus : {hasKey: profile?.hasKey, protected: profile?.hasKey}
  const banner = $('dpapiStatusBanner')
  banner.replaceChildren()
  if (ks.needsMigration && !ks.protected) {
    banner.className = 'security-banner warn'
    banner.append(
      el('div', {}, [
        el('strong', {text: '发现旧版明文 API Key 配置'}),
        el('div', {className: 'hint-inline', text: '迁移将使用当前 Windows 账户加密密钥，并移除明文。'}),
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
    banner.append(el('span', {text: '密钥已由 Windows DPAPI 加密，仅用于当前地址。'}))
  } else {
    banner.className = 'security-banner'
    banner.append(el('span', {text: '尚未保存密钥。保存时由 Windows DPAPI 加密。'}))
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
                toast(`已删除模板“${tpl.name}”`)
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
      el('div', {className: 'inline-gap mt-8'}, actions),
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
    const res = await api('settings', {notePrices: nextPrices})
    applyInitPayload(res)
    if ($('profileEdit').value === state.config.activeProfileId) state.editPrices = state.config.notePrices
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
  const isDetailed = 'originalVideos' in cats
  const cells = isDetailed ? [
    ['磁盘可用空间', formatBytes(storage.freeBytes)],
    ['原始视频（受保护）', formatBytes(cats.originalVideos || 0)],
    ['下载视频', formatBytes(cats.downloadedVideos || 0)],
    ['音频缓存 (WAV)', formatBytes(cats.audioCache || 0)],
    ['PPT 图片 (JPG)', formatBytes(cats.slideImages || 0)],
    ['OCR 与逐字稿', formatBytes(cats.ocrTranscripts || 0)],
    ['AI 笔记与版本', formatBytes(cats.aiNotes || 0)],
    ['本地模型', formatBytes(cats.localModels || 0)],
    ['临时文件', formatBytes(cats.tempFiles || 0)],
  ] : [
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
  if (isDetailed) {
    if ($('storageVideosDirInput') && document.activeElement !== $('storageVideosDirInput')) {
      $('storageVideosDirInput').value = storage.videosDir || ''
    }
    const perBox = $('storagePerCourseList')
    if (perBox) {
      perBox.replaceChildren()
      const rows = storage.perCourse || []
      if (!rows.length) {
        perBox.append(el('p', {className: 'muted-empty', text: '暂无课程存储记录。'}))
      } else {
        for (const r of rows) {
          const btns = []
          if (r.audioBytes > 0) {
            btns.push(el('button', {
              className: 'btn-secondary btn-sm',
              text: '清音频缓存',
              onClick: async () => {
                try {
                  const res = await api('storage-clean-cache', {sessionId: r.sessionId, cleanAudio: true, cleanSlides: false})
                  toast(`已清理音频缓存，释放 ${formatBytes(res.bytesFreed)}（笔记已保留）`, 'success')
                  await loadStorageDetail()
                } catch (err) { toast(err, 'error') }
              },
            }))
          }
          if (r.hasDownloadedVideo) {
            btns.push(el('button', {
              className: 'btn-danger-ghost btn-sm',
              text: '删除下载视频',
              onClick: () => openConfirmModal(
                '确认删除下载的视频？',
                `将仅删除《${r.course}》的云端下载视频（释放 ${formatBytes(r.downloadedVideoBytes)}）。已生成的 AI 笔记、逐字稿和 PPT 均会完整保留。`,
                async () => {
                  const res = await api('session/media-delete-downloaded', {sessionId: r.sessionId, confirmed: true})
                  toast(res.message || '已删除下载视频', 'success')
                  await loadStorageDetail()
                },
              ),
            }))
          }
          perBox.append(el('div', {className: 'task-item'}, [
            el('div', {className: 'task-item-head'}, [
              el('div', {className: 'inline-gap'}, [
                el('strong', {text: r.course}),
                el('span', {className: 'badge', text: formatBytes(r.totalBytes)}),
                r.hasOriginalVideo ? el('span', {className: 'tag-subtle', text: '含受保护原始视频'}) : null,
              ]),
              el('div', {className: 'inline-gap'}, btns),
            ]),
            el('p', {
              className: 'hint-text',
              text: `笔记 ${formatBytes(r.noteBytes)} · 逐字稿/OCR ${formatBytes(r.transcriptOcrBytes)} · PPT ${formatBytes(r.slideBytes)} · 音频 ${formatBytes(r.audioBytes)}`
                + (r.downloadedVideoBytes ? ` · 下载视频 ${formatBytes(r.downloadedVideoBytes)}` : '')
                + (r.originalVideoBytes ? ` · 原始视频 ${formatBytes(r.originalVideoBytes)}` : ''),
            }),
          ]))
        }
      }
    }
  }
}

async function loadStorageDetail() {
  try {
    const detail = await api('storage-detail')
    state.storageDetail = detail
    renderStorageStats(detail)
  } catch (err) { toast(err, 'error') }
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
function astraBackgroundNotice(baseURL) {
  return /^https:\/\/api\.openai\.com(?::443)?\/v1\/?$/i.test(String(baseURL || '').trim())
    ? 'OpenAI 将在后台分析并临时保存响应数据，拾课按原任务编号查询结果。'
    : ''
}

function isAstraModelId(model) {
  return /^gpt-6\.3-astra(?:-\d{4}-\d{2}-\d{2})?$/i.test(String(model || '').trim())
}

function updateGenerateModalPrivacy() {
  if (!state.config || !state.genTarget) return
  const cfg = profileById($('genProfile').value)
  $('generateForm').querySelector('[type=submit]').disabled = !cfg
  if (!cfg) {
    $('genPrivacyBox').textContent = '当前仅本地离线。请选择本次生成使用的方案，或取消并保留本地素材。'
    return
  }
  const useAstra = Boolean(cfg.astraDirectVideo && $('genUseAstraVideo')?.checked)
  const confirmRow = $('genAstraConfirmRow')
  const confirmChk = $('genAstraUploadConfirm')
  if (confirmRow) confirmRow.hidden = !useAstra
  if (!useAstra && confirmChk) confirmChk.checked = false
  $('genStrategy').disabled = useAstra
  $('genForceRefresh').disabled = useAstra

  if (useAstra) {
    const media = state.genTarget.media || {}
    const sizeText = media.sizeBytes ? formatBytes(media.sizeBytes) : '未知大小'
    const fileLabel = media.fileName ? `${media.fileName}（${sizeText}）` : '当前关联本地视频'
    const priceNote = state.astraVideo?.referencePriceNote || '按实际检视的视频画面/音频与输出 Token 计费（官方标准档参考：输入 $8 / 1M tokens、输出 $40 / 1M tokens；实际费用以服务商账单为准）。'
    const modelWarn = isAstraModelId(cfg.model) ? '' : ` 注意：当前模型为 ${cfg.model || '未配置'}，需改为 gpt-6.3-astra 方可执行，系统不会自动切换服务商。`
    $('genPrivacyBox').textContent =
      `【上传范围与费用提示】经您本次确认后，将把本课已授权的本地视频原文件 ${fileLabel}（包含画面与音频）通过 OpenAI 官方 Files + Responses（video_read）接口上传至 ${cfg.baseURL}（模型：${cfg.model}）直接分析，完成后尝试自动删除云端临时文件。不会用逐字稿或抽帧冒充视频理解，不会自动切换服务商。${astraBackgroundNotice(cfg.baseURL)}${priceNote}${modelWarn}`
    return
  }
  const scope = cfg.vision ? '逐字稿、打点、课件文字及最多 8 张压缩 PPT 关键帧' : '逐字稿、打点及课件文字（音频与图片留在本机）'
  $('genPrivacyBox').textContent = `将把${scope}发送至 ${cfg.baseURL}（模型：${cfg.model}），可能产生对话费用。若生成期间您手动编辑了笔记，系统将触发冲突对比，不会静默覆盖手改稿。`
}

function openGenerateModal(session) {
  state.genTarget = {
    course: session.course,
    sessionId: session.session_id,
    revision: session.note_revision,
    media: session.media || null,
  }
  $('genModalCourseInfo').textContent = `课程：《${session.course}》 · 时长 ${formatDuration(session.duration)}`
  $('genTemplate').value = session.note?.intelligence?.template_id || session.templateId || suggestedTemplate(session.course).id
  $('genStrategy').value = state.config.chunkStrategy || 'hybrid'
  $('genRequirements').value = state.config.noteRequirements || ''
  $('genForceRefresh').checked = false

  const select = $('genProfile')
  select.replaceChildren(...state.config.modelProfiles.map(p => new Option(
    p.name + ' · ' + p.model + ' · ' + profileStatus(p)[1], p.id)))
  if (state.config.offlineOnly) select.add(new Option('纯离线 · 请选择本次方案', ''), 0)
  select.value = state.config.offlineOnly ? '' : state.config.activeProfileId
  resetGenerateProfile()
  $('modalGenerate').showModal()
}

function resetGenerateProfile() {
  const session = state.genTarget
  const cfg = profileById($('genProfile').value)
  $('genAstraConfirmRow').hidden = true
  const astraBox = $('genAstraVideoBox')
  const astraUse = $('genUseAstraVideo')
  const astraConfirm = $('genAstraUploadConfirm')
  const astraMeta = $('genAstraVideoMeta')
  const astraEnabled = Boolean(cfg?.astraDirectVideo)
  if (astraBox && astraUse && astraConfirm && astraMeta) {
    astraBox.hidden = !astraEnabled
    astraUse.checked = false
    astraConfirm.checked = false
    if (astraEnabled) {
      const media = session.media || {}
      const maxBytes = state.astraVideo?.maxVideoBytes || (512 * 1024 * 1024)
      const fmt = String(media.containerFormat || '').toLowerCase()
      const validFmt = fmt === 'mp4' || fmt === 'webm'
      const hasVideo = Boolean(media.available && media.mediaType !== 'audio')
      const withinSize = Number(media.sizeBytes || 0) > 0 && Number(media.sizeBytes || 0) <= maxBytes
      if (!hasVideo) {
        astraUse.disabled = true
        astraMeta.textContent = '当前课程未关联可用的本地视频（或为纯音频），无法使用直接视频理解；可先关联本地 MP4/WebM 视频，或继续使用原有本地逐字稿生成。'
      } else if (!validFmt) {
        astraUse.disabled = true
        astraMeta.textContent = `已关联本地视频：${media.fileName || '视频'}（格式 ${fmt || '未知'}），官方直传仅支持 MP4 / WebM。`
      } else if (!withinSize) {
        astraUse.disabled = true
        astraMeta.textContent = `已关联本地视频：${media.fileName || '视频'}（${formatBytes(media.sizeBytes)}），超过单文件 ${formatBytes(maxBytes)} 上限。`
      } else {
        astraUse.disabled = false
        astraMeta.textContent = `已关联本地视频：${media.fileName || '视频'} · ${fmt.toUpperCase()} · ${formatBytes(media.sizeBytes)}（含画面与音频，须勾选下方逐任务授权确认后才会上传）。`
      }
    }
  }
  updateGenerateModalPrivacy()
}

function openMetadataModal(item) {
  state.metaTargetSid = item.session_id
  $('metaError').hidden = true
  $('metaCourse').defaultValue = $('metaCourse').value = item.course || ''
  $('metaSemester').value = item.semester || ''
  $('metaTeacher').value = item.teacher || ''
  $('metaWeek').value = item.week || ''
  $('metaSection').value = item.section || ''
  $('metaTags').value = (item.tags || []).join(', ')
  $('metaFavorite').checked = Boolean(item.favorite)
  $('modalMetadata').showModal()
  $('metaCourse').focus()
  $('metaCourse').select()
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
  for (const selId of ['setNoteTemplate', 'genTemplate', 'offTemplate', 'taskTemplate', 'schedTemplate']) {
    const sel = $(selId)
    if (!sel) continue
    const prev = sel.value
    sel.replaceChildren()
    if (selId === 'schedTemplate') sel.add(new Option('按课程名自动匹配', ''))
    for (const tpl of state.templates) sel.add(new Option(`${tpl.name} (${tpl.id})`, tpl.id))
    if (prev) sel.value = prev
  }
}

function applyInitPayload(data) {
  state.appVersion = data.appVersion || ''
  state.runtimeMode = data.runtimeMode || 'source'
  state.releasesUrl = data.releasesUrl || 'https://github.com/Cyc-io/lecture-desk/releases'
  if ($('sidebarVersionLabel') && state.appVersion) {
    $('sidebarVersionLabel').textContent = `中国药科大学 · v${state.appVersion}`
  }
  if ($('updateCurrentLabel') && state.appVersion) {
    const modeMap = {portable: 'Windows 便携版', installed: 'Windows 安装版', source: '源码运行模式'}
    const suffix = state.runtimeMode === 'source'
      ? '当前为源码运行模式，仅做只读检查，可用 git pull 或前往 Releases 更新。'
      : '支持从官方 GitHub Releases 下载并经 SHA-256 校验后一键更新，离线环境下不受影响。'
    $('updateCurrentLabel').textContent =
      `当前版本：v${state.appVersion}（${modeMap[state.runtimeMode] || state.runtimeMode}）· ${suffix}`
  }
  if ($('openReleasesLink') && state.releasesUrl) $('openReleasesLink').href = state.releasesUrl
  if ($('prefCheckUpdateStartup')) $('prefCheckUpdateStartup').checked = Boolean(data.preferences?.checkUpdatesOnStartup)
  if ($('prefIncludePrerelease')) $('prefIncludePrerelease').checked = Boolean(data.preferences?.includePrereleaseUpdates)
  state.config = data.settings
  state.astraVideo = data.astraVideo || null
  state.keyStatus = data.keyStatus || data.settings?.keyStatus
  state.presets = data.presets || {}
  state.templates = data.templates || []
  if (data.preferences) state.preferences = {...state.preferences, ...data.preferences}
  if (data.modelStatus) renderLocalModels(data.modelStatus)
  if (data.resourcePolicy?.active) renderResourcePolicySummary(data.resourcePolicy.active)

  applyTheme(state.preferences.theme || 'system')
  populateTemplateSelects()
  for (const prefix of ['off', 'task']) updateCourseTemplate(prefix)
  updateTopSecurityIndicators()
  updatePrivacyHints()
  updateOfflineModeUI()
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
  if (state.waitingForLibrary && s.libraryReady) {
    await refreshLibrary(true)
    state.waitingForLibrary = false
    maybeOnboard()
  }
}

function maybeOnboard() {
  if (!state.preferences.onboardingCompleted && !state.sessions.length && state.view === 'dashboard') openOnboarding(1)
}

async function pollLoop() {
  try {
    await pollNow()
    state.pollTick++
    if (!state.importing && state.view === 'tasks' && state.pollTick % 2 === 1) {
      const tabs = await api('browser-tabs')
      renderTabs(tabs)
    }
  } catch (err) {
    if (err instanceof TypeError) toast('本地服务已断开，请检查启动窗口', 'error')
  }
  setTimeout(pollLoop, 1000)
}

function setNavigation(open) {
  $('appShell').classList.toggle('sidebar-open', open)
  $('openSidebar').setAttribute('aria-expanded', String(open))
  if (open) $('closeSidebar').focus()
  else if ($('sidebar').contains(document.activeElement) && $('openSidebar').offsetWidth) $('openSidebar').focus()
}

function setPopover(buttonId, panelId, open) {
  $(panelId).hidden = !open
  $(buttonId).setAttribute('aria-expanded', String(open))
}

function bindEvents() {
  // Navigation & mobile sidebar
  for (const btn of qsa('#mainNav .nav-item')) {
    btn.addEventListener('click', () => navigate(btn.dataset.view))
  }
  $('openSidebar').addEventListener('click', () => setNavigation(true))
  $('closeSidebar').addEventListener('click', () => setNavigation(false))
  $('sidebarBackdrop').addEventListener('click', () => setNavigation(false))
  window.matchMedia('(max-width: 1080px)').addEventListener('change', () => setNavigation(false))
  document.addEventListener('focusin', e => {
    if (!$('sidebar').contains(e.target) && $('appShell').classList.contains('sidebar-open')) setNavigation(false)
  })
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape' || qs('dialog[open]')) return
    if ($('appShell').classList.contains('sidebar-open')) setNavigation(false)
    for (const [button, panel] of [['notifBellBtn', 'notifPopover'], ['topMoreBtn', 'topMorePopover']]) {
      if (!$(panel).hidden) {
        setPopover(button, panel, false)
        $(button).focus()
      }
    }
    if (document.activeElement === $('globalSearchInput') && !$('globalSearchInput').value) $('globalSearchInput').blur()
  })
  $('topLivePill').addEventListener('click', () => navigate('tasks'))
  $('topKeyPill').addEventListener('click', () => showProfiles($('profileMenu').hidden))
  document.addEventListener('click', e => {
    if (!e.target.closest('#profileSwitcher')) showProfiles(false)
  })
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !$('profileMenu').hidden) {
      showProfiles(false)
      $('topKeyPill').focus()
    }
  })
  $('profileSettings').onclick = () => {
    showProfiles(false)
    navigate('settings')
    activateSettingsTab('api')
  }
  $('profileTest').onclick = async () => {
    const cfg = state.config
    $('profileTest').disabled = true
    $('profileLatency').textContent = '测试中…'
    try {
      const res = await api('key-test', {baseURL: cfg.baseURL, model: cfg.model})
      if (cfg === state.config) $('profileLatency').textContent = '连通成功 · ' + res.latencyMs + ' ms'
    } catch (err) {
      if (cfg === state.config) $('profileLatency').textContent = err.message
    } finally { $('profileTest').disabled = state.config.offlineOnly }
  }
  const editing = () => profileById($('profileEdit').value)
  $('profileEdit').onchange = () => editProfile(editing())
  $('profileNew').onclick = () => editProfile(null)
  $('profileCopy').onclick = () => editProfile(editing(), true)
  $('profileActivate').onclick = () => changeProfile(editing().id)
  $('profileDelete').onclick = () => {
    const p = editing()
    openConfirmModal('删除模型方案', '删除“' + p.name + '”？该地址的密钥会保留。删除当前方案将进入纯离线模式。', () => changeProfile(p.id, true))
  }
  $('genProfile').onchange = resetGenerateProfile
  $('onbBaseUrl').oninput = () => { $('onbApiKey').value = '' }
  $('onbPreset').addEventListener('change', () => { $('onbApiKey').value = '' })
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
  $('notifBellBtn').addEventListener('click', () => {
    setPopover('notifBellBtn', 'notifPopover', $('notifPopover').hidden)
    if (!$('notifPopover').hidden) $('bellDot').hidden = true
  })
  $('clearNotifBtn').addEventListener('click', () => {
    state.notifications = []
    renderNotificationPopover()
  })
  document.addEventListener('click', e => {
    if (!e.target.closest('.notif-wrap')) setPopover('notifBellBtn', 'notifPopover', false)
    if (!e.target.closest('.more-wrap') || e.target.closest('.more-menu-item')) setPopover('topMoreBtn', 'topMorePopover', false)
  })
  $('topMoreBtn').addEventListener('click', () => setPopover('topMoreBtn', 'topMorePopover', $('topMorePopover').hidden))
  $('moreExportDiagBtn')?.addEventListener('click', async () => {
    $('topMorePopover').hidden = true
    try {
      toast('正在打包脱敏诊断日志…')
      const res = await api('diagnostics-export')
      if (res.downloadUrl) triggerDownload(res.downloadUrl, res.fileName)
      toast(`已导出脱敏诊断日志：${res.fileName}`, 'success')
    } catch (err) { toast(err, 'error') }
  })
  $('moreCleanCacheBtn')?.addEventListener('click', () => {
    $('topMorePopover').hidden = true
    runOneClickCacheCleanup()
  })
  $('moreOpenStorageBtn')?.addEventListener('click', () => {
    $('topMorePopover').hidden = true
    navigate('settings')
    activateSettingsTab('storage')
  })
  $('moreOpenDiagBtn')?.addEventListener('click', () => {
    $('topMorePopover').hidden = true
    navigate('settings')
    activateSettingsTab('diagnostics')
  })

  // Global Search (Ctrl+K)
  $('globalSearchInput').addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.isComposing) {
      $('libSearchInput').value = $('globalSearchInput').value
      navigate('library')
      runFullTextSearch()
    }
  })
  document.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault()
      setNavigation(false)
      showProfiles(false)
      setPopover('notifBellBtn', 'notifPopover', false)
      setPopover('topMoreBtn', 'topMorePopover', false)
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

  // Dashboard 2-entry offline-first workflow controls
  for (const card of qsa('#dashEntryHero [data-entry]')) {
    card.addEventListener('click', () => setDashboardEntry(card.dataset.entry))
  }
  $('offWxLoginBtn')?.addEventListener('click', async () => {
    try {
      const res = await api('eval-capture-start')
      renderEvalState(res)
      startEvalCapturePoll()
      toast('请在 PC 微信中打开学校小程序以完成登录', 'info')
    } catch (err) {
      toast(err, 'error')
      if ($('offWxStatusLine')) $('offWxStatusLine').textContent = err.message
    }
  })
  $('offWxStopLoginBtn')?.addEventListener('click', async () => {
    stopEvalCapturePoll()
    try { renderEvalState(await api('eval-capture-stop')) } catch (err) { toast(err, 'error') }
  })
  $('offWxLoadCaptureBtn')?.addEventListener('click', async () => {
    try {
      const res = await api('eval-preview')
      renderEvalState(res)
      await loadWxCourses()
      toast(`已同步 ${state.wxCourses.length} 门课程`, 'success')
    } catch (err) { toast(err, 'error') }
  })
  $('offWxRefreshCoursesBtn')?.addEventListener('click', async () => {
    try {
      const raw = $('offWxTerm')?.value || ''
      const [sy, tm] = raw.includes('|') ? raw.split('|') : ['', '']
      await loadWxCourses(sy, tm)
      toast(`已同步 ${state.wxCourses.length} 门课程`, 'success')
    } catch (err) { toast(err, 'error') }
  })
  $('offWxTerm')?.addEventListener('change', async e => {
    const raw = e.target.value || ''
    const [sy, tm] = raw.includes('|') ? raw.split('|') : ['', '']
    try { await loadWxCourses(sy, tm) } catch (err) { toast(err, 'error') }
  })
  $('offWxCourse')?.addEventListener('change', async () => {
    try { await loadWxCourseVideos() } catch (err) { toast(err, 'error') }
  })
  $('offWxSelectAllBtn')?.addEventListener('click', () => {
    const boxes = [...$('offWxVideoList').querySelectorAll('input[type=checkbox]')]
    if (!boxes.length) return
    const allChecked = boxes.every(b => b.checked)
    for (const b of boxes) {
      b.checked = !allChecked
      if (b.checked) state.wxSelectedVideoIds.add(b.value)
      else state.wxSelectedVideoIds.delete(b.value)
    }
    if ($('offWxVideoCount')) $('offWxVideoCount').textContent = `共 ${state.wxVideos.length} 节回放 · 已勾选 ${state.wxSelectedVideoIds.size} 节`
    syncWxCourseName()
  })
  $('offMode').addEventListener('change', updateOfflineModeUI)
  $('offUseAstraVideo')?.addEventListener('change', updateOfflineModeUI)
  for (const button of qsa('[data-course-mode]')) button.addEventListener('click', () => setCourseMode(button.dataset.courseMode))
  $('setAstraDirectVideo')?.addEventListener('change', event => {
    $('setAstraDirectVideoDetails').open = event.target.checked
  })
  $('genUseAstraVideo')?.addEventListener('change', updateGenerateModalPrivacy)
  $('addSchedRuleBtn')?.addEventListener('click', async () => {
    const course = $('schedCourse').value.trim()
    const section = $('schedSection').value.trim()
    const startTime = $('schedStart').value.trim()
    const endTime = $('schedEnd').value.trim()
    if (!course) return toast('请填写课程名称', 'warning')
    if (!section && !(startTime && endTime)) return toast('请填写节次（如 第1-2节）或完整时间段', 'warning')
    const next = [...(state.config?.weeklySchedule || []), {
      weekday: Number($('schedWeekday').value || 1),
      section,
      startTime,
      endTime,
      course,
      templateId: $('schedTemplate').value || '',
    }]
    await saveWeeklySchedule(next)
    $('schedCourse').value = ''
    $('schedSection').value = ''
  })

  function stripMediaExt(name) {
    return String(name || '').replace(/\.(mp4|mp3|wav|m4a|aac|flac|ogg|m4v|mov|mkv|webm)$/i, '')
  }

  function applyLocalFiles(fileList) {
    const files = [...(fileList || [])]
    state.offlineLocalFiles = files
    const chips = $('offLocalFileChips')
    const clearBtn = $('offClearLocalFilesBtn')
    if (!files.length) {
      if (chips) { chips.hidden = true; chips.replaceChildren() }
      if (clearBtn) clearBtn.hidden = true
      prefill('off', '')
      $('offLocalSummary').textContent = ''
      return
    }
    $('offLocalPathInput').value = ''
    state.offlineLocalPaths = []
    prefill('off', cleanCourseName(files[0].name, true))
    applyScheduleMatch(files[0].name, files[0].lastModified || Date.now())
    $('offLocalSummary').textContent = files.length === 1
      ? `已选择本地媒体：${files[0].name} (${formatBytes(files[0].size)})`
      : `已批量选择 ${files.length} 个本地音视频文件（将按任务队列依次解析，纯音频自动跳过抽帧/OCR）`
    if (chips) {
      chips.hidden = false
      chips.replaceChildren(...files.map((f, idx) => el('span', {className: 'file-chip'}, [
        el('span', {text: `${f.name} (${formatBytes(f.size)})`}),
        el('button', {
          type: 'button',
          className: 'file-chip-rm',
          text: '×',
          onClick: () => {
            const next = state.offlineLocalFiles.filter((_, i) => i !== idx)
            applyLocalFiles(next)
          },
        }),
      ])))
    }
    if (clearBtn) clearBtn.hidden = false
    api('storage-estimate', {mode: $('offMode').value, fileSize: files.reduce((a, f) => a + f.size, 0), keepVideo: true})
      .then(est => { $('offCapacityHint').textContent = `预估需空间 ${formatBytes(est.estimatedBytes)} · ${est.sufficient ? '空间充足' : '空间偏紧'}` })
      .catch(() => {})
  }

  $('offPickLocalFileBtn').addEventListener('click', () => $('offLocalFileInput').click())
  $('offClearLocalFilesBtn')?.addEventListener('click', () => {
    $('offLocalFileInput').value = ''
    applyLocalFiles([])
  })
  $('offLocalFileInput').addEventListener('change', () => applyLocalFiles($('offLocalFileInput').files))

  const dropzone = $('offLocalDropzone')
  if (dropzone) {
    for (const evName of ['dragenter', 'dragover']) {
      dropzone.addEventListener(evName, e => {
        e.preventDefault()
        e.stopPropagation()
        dropzone.classList.add('dragover')
      })
    }
    for (const evName of ['dragleave', 'drop']) {
      dropzone.addEventListener(evName, e => {
        e.preventDefault()
        e.stopPropagation()
        dropzone.classList.remove('dragover')
      })
    }
    dropzone.addEventListener('drop', e => {
      const files = [...(e.dataTransfer?.files || [])]
      if (files.length) applyLocalFiles([...state.offlineLocalFiles, ...files])
    })
  }

  $('offProbeLocalBtn').addEventListener('click', async () => {
    const raw = $('offLocalPathInput').value.trim()
    if (!raw) return toast('请输入本机音视频完整路径', 'warning')
    const paths = raw.split(/[;；\n]+/).map(s => s.trim()).filter(Boolean)
    try {
      const res = await api('offline-probe-local', {paths, mode: $('offMode').value})
      state.offlineLocalPaths = paths
      state.offlineLocalFiles = []
      if ($('offLocalFileChips')) { $('offLocalFileChips').hidden = true; $('offLocalFileChips').replaceChildren() }
      if ($('offClearLocalFilesBtn')) $('offClearLocalFilesBtn').hidden = true
      populateCameraSelectors(res.multicam?.tracks || [])
      state.offlineRecommendation = res.recommendation
      renderRecommendHint()
      if (res.capacityEstimate) {
        $('offCapacityHint').textContent = `预估需空间 ${formatBytes(res.capacityEstimate.estimatedBytes)} · ${res.capacityEstimate.sufficient ? '磁盘充足' : '磁盘空间不足'}`
      }
      $('offLocalSummary').textContent = (res.multicam?.notes || []).join(' ')
      prefill('off', cleanCourseName(paths[0], true))
      applyScheduleMatch(paths[0], null)
      const dupBox = $('offDuplicateBanner')
      if (res.duplicates?.length) {
        dupBox.hidden = false
        const d = res.duplicates[0]
        dupBox.replaceChildren(
          el('span', {text: `检测到同一媒体已有记录《${d.course}》，可直接打开复用缓存：`}),
          el('button', {className: 'btn-secondary btn-sm', text: '打开已有记录', onClick: () => openSessionInReader(d.sessionId)}),
        )
      } else {
        dupBox.hidden = true
      }
      toast(res.mediaType === 'audio' ? '检测到纯音频文件，将自动跳过抽帧与 OCR' : '本地媒体探测完成', 'success')
    } catch (err) { toast(err, 'error') }
  })

  $('offStartBtn').addEventListener('click', async () => {
    const mode = $('offMode').value
    const isWxBatch = state.dashEntry === 'cloud_offline'
    if (isWxBatch && !state.wxSelectedVideoIds.size) {
      return toast('请先同步课程并勾选至少 1 节要分析的回放视频', 'warning')
    }
    const courseObj = state.wxCourses.find(c => c.classId === ($('offWxCourse')?.value || ''))
    const course = $('offCourse').value.trim() || (isWxBatch ? (courseObj?.courseName || '云课堂回放') : '')
    if (!course) return toast('请填写课程名称', 'warning')
    const wantAstraDirect = Boolean(
      state.config?.astraDirectVideo
      && state.dashEntry === 'local_mp4'
      && mode !== 'assets_only'
      && $('offUseAstraVideo')?.checked
    )
    const runStart = async (directConfirmed = false, directConsent = null) => {
      const common = {
        course,
        mode,
        preset: $('offPreset').value || 'general',
        templateId: $('offTemplate').value || state.config?.noteTemplate || 'standard',
        week: state.matchedLessonMeta?.weekMeta || state.matchedLessonMeta?.week || '',
        section: state.matchedLessonMeta?.section || '',
        timeRanges: $('offTimeRanges').value.trim() || null,
        slideOffsetSec: Number($('offSlideOffset').value || 0),
        slideInterval: Number($('offSlideInterval').value || 3),
        slideDiffThreshold: Number($('offSlideDiff').value || 0.02),
        enableOcr: $('offEnableOcr').checked,
        enableFilter: $('offEnableFilter').checked,
        vision: $('offVision').checked,
        keepVideo: $('offKeepVideo').checked,
        ...(wantAstraDirect ? {
          directVideo: true,
          directVideoConfirmed: directConfirmed,
          directVideoConsent: directConsent,
        } : {}),
        assets: {
          audio: $('offAssetAudio').checked,
          transcript: $('offAssetTranscript').checked,
          slides: $('offAssetSlides').checked,
          ocr: $('offAssetOcr').checked,
        },
        ...(state.stagedCourseware ? {
          coursewarePath: state.stagedCourseware.filePath,
          coursewareName: state.stagedCourseware.fileName,
          coursewareScope: $('offCoursewareScope')?.value || 'matched_only',
        } : {}),
        ...(mode !== 'assets_only' ? destinationPayload() : {}),
      }
      try {
        if (state.dashEntry === 'cloud_offline') {
          const selected = [...state.wxSelectedVideoIds]
          if (!selected.length) return toast('请先勾选至少 1 节回放视频', 'warning')
          if (selected.length > 20) return toast('单次最多批量加入 20 节回放视频，请分批加入', 'warning')
          const btn = $('offStartBtn')
          btn.disabled = true
          try {
            const res = await api('wx-videos-enqueue', {
              ...common,
              videos: selected.map(id => ({videoId: id})),
              cameraMode: $('offWxCameraMode')?.value || 'auto',
            })
            clearStagedCoursewareUI()
            toast(`已加入 ${res.count || selected.length} 节回放视频离线分析队列`, 'success')
            navigate('tasks')
            await pollNow()
          } finally {
            btn.disabled = false
          }
        } else if (state.dashEntry === 'local_mp4') {
          if (state.offlineLocalFiles.length > 0) {
            for (const f of state.offlineLocalFiles) {
              const cName = state.offlineLocalFiles.length === 1 ? course : `${course} · ${stripMediaExt(f.name)}`.slice(0, 90)
              const res = await fetch('/api/offline-upload', {
                method: 'POST',
                body: f,
                headers: {
                  'X-Lecture': '1',
                  'X-Video': encodeURIComponent(JSON.stringify({...common, course: cName, fileName: f.name})),
                },
              })
              const body = await res.json()
              if (!res.ok) throw new Error(body.error || '上传入队失败')
            }
            applyLocalFiles([])
            clearStagedCoursewareUI()
            $('offLocalFileInput').value = ''
            toast(wantAstraDirect ? '已开始 GPT-6.3 Astra 直接视频笔记任务' : '本地音视频已加入离线解析队列', 'success')
            navigate('tasks')
            await pollNow()
          } else {
            const raw = $('offLocalPathInput').value.trim()
            const paths = raw ? raw.split(/[;；\n]+/).map(s => s.trim()).filter(Boolean) : state.offlineLocalPaths
            if (!paths.length) return toast('请拖拽/选择本地音视频，或输入本机文件路径', 'warning')
            const aSel = $('offAudioSource').value
            const sSel = $('offSlideSource').value
            const isExplicitMulticam = paths.length > 1 && paths.length <= 3 && ((aSel && aSel !== 'auto') || (sSel && sSel !== 'auto'))
            if (paths.length > 1 && !isExplicitMulticam) {
              const batchItems = paths.map(p => {
                const base = stripMediaExt(p.split(/[\\/]/).pop() || '')
                return {...common, course: `${course} · ${base}`.slice(0, 90), sourceKind: 'local', filePath: p}
              })
              await api('offline-batch', {items: batchItems})
              toast(`已批量加入 ${batchItems.length} 个本地音视频解析任务`, 'success')
            } else {
              const pickPath = sel => {
                const m = /^local-(\d+)$/.exec(sel || '')
                return m ? (paths[Number(m[1]) - 1] || paths[0]) : paths[0]
              }
              await api('offline-enqueue', {
                ...common,
                sourceKind: 'local',
                audioFilePath: pickPath(aSel),
                slideFilePath: pickPath(sSel),
              })
              toast(wantAstraDirect ? `已开始 GPT-6.3 Astra 直接视频理解：《${course}》` : `已开始本地直读解析：《${course}》`, 'success')
            }
            clearStagedCoursewareUI()
            navigate('tasks')
            await pollNow()
          }
        }
      } catch (err) { toast(err, 'error') }
    }

    if (wantAstraDirect) {
      if ($('offTimeRanges').value.trim()) {
        return toast('GPT-6.3 Astra 直接视频理解会上传完整本地视频，暂不支持自定义时间段裁剪；请清空时间段后再确认', 'warning')
      }
      const maxBytes = state.astraVideo?.maxVideoBytes || (512 * 1024 * 1024)
      const priceNote = state.astraVideo?.referencePriceNote || '按实际检视的视频画面/音频与输出 Token 计费（官方标准档参考：输入 $8 / 1M、输出 $40 / 1M）。'
      if (state.offlineLocalFiles.length > 0) {
        if (state.offlineLocalFiles.length > 1) {
          return toast('GPT-6.3 Astra 直接视频理解需逐任务确认单个本地视频，请一次仅选择 1 个 MP4/WebM 文件', 'warning')
        }
        const f = state.offlineLocalFiles[0]
        if (f.size > maxBytes) {
          return toast(`文件 ${f.name}（${formatBytes(f.size)}）超过 512 MB 单文件上限，请压缩或改用本地离线解析`, 'warning')
        }
        const consent = {
          baseURL: state.config.baseURL,
          model: state.config.model,
          fileName: f.name,
          sizeBytes: f.size,
        }
        openConfirmModal(
          '确认上传本地视频至 GPT-6.3 Astra',
          `本次任务将把已授权的本地视频“${f.name}”（${formatBytes(f.size)}，包含画面与音频）通过 OpenAI 官方 Files + Responses（video_read）接口上传至 ${state.config.baseURL}（模型：${state.config.model}）直接生成笔记，完成后尝试自动删除云端临时文件。不会用逐字稿或抽帧冒充，也不会自动切换服务商。${astraBackgroundNotice(state.config.baseURL)}${priceNote} 确认继续并承担相应费用？`,
          () => runStart(true, consent),
        )
        return
      }
      const raw = $('offLocalPathInput').value.trim()
      const paths = raw ? raw.split(/[;；\n]+/).map(s => s.trim()).filter(Boolean) : state.offlineLocalPaths
      if (!paths.length) return toast('请先选择或填写要分析的本地 MP4/WebM 视频', 'warning')
      if (paths.length > 1) {
        return toast('GPT-6.3 Astra 直接视频理解需逐任务确认单个本地视频，请一次仅输入 1 个 MP4/WebM 路径', 'warning')
      }
      try {
        const probe = await api('offline-probe-local', {paths: [paths[0]], mode})
        const fInfo = probe.files?.[0]
        if (!fInfo || !fInfo.hasVideo) {
          return toast('目标文件为纯音频或不含有效视频轨，无法使用 GPT-6.3 Astra 直接视频理解', 'warning')
        }
        const fmt = String(fInfo.containerFormat || '').toLowerCase()
        if (fmt !== 'mp4' && fmt !== 'webm') {
          return toast(`文件格式（${fmt || '未知'}）不受支持，GPT-6.3 Astra 直传仅支持 MP4 / WebM`, 'warning')
        }
        if (Number(fInfo.sizeBytes || 0) > maxBytes) {
          return toast(`文件 ${fInfo.fileName}（${formatBytes(fInfo.sizeBytes)}）超过 512 MB 单文件上限`, 'warning')
        }
        const consent = {
          baseURL: state.config.baseURL,
          model: state.config.model,
          fileName: fInfo.fileName,
          sizeBytes: fInfo.sizeBytes,
          fingerprint: fInfo.fingerprint,
        }
        openConfirmModal(
          '确认上传本地视频至 GPT-6.3 Astra',
          `本次任务将把已授权的本地视频“${fInfo.fileName}”（${fmt.toUpperCase()} · ${formatBytes(fInfo.sizeBytes)} · 时长 ${formatDuration(fInfo.duration)}，包含${fInfo.hasAudio ? '画面与音频' : '视频画面（无音轨）'}）通过 OpenAI 官方 Files + Responses（video_read）接口上传至 ${state.config.baseURL}（模型：${state.config.model}）直接生成笔记，完成后尝试自动删除云端临时文件。不会用逐字稿或抽帧冒充，也不会自动切换服务商。${astraBackgroundNotice(state.config.baseURL)}${priceNote} 确认继续并承担相应费用？`,
          () => runStart(true, consent),
        )
      } catch (err) { toast(err, 'error') }
      return
    }
    await runStart(false, null)
  })

  // Resource Policy buttons
  for (const btn of qsa('#policySelector .seg-btn')) {
    btn.addEventListener('click', async () => {
      try {
        const res = await api('resource-policy', {policyId: btn.dataset.policy})
        renderResourcePolicySummary(res.active)
        toast(`已切换至${res.active.name}`, 'success')
      } catch (err) { toast(err, 'error') }
    })
  }
  $('applyPolicyConcBtn').addEventListener('click', async () => {
    try {
      const res = await api('resource-policy', {
        netConcurrency: Number($('policyNetConc').value),
        cpuConcurrency: Number($('policyCpuConc').value),
        aiConcurrency: Number($('policyAiConc').value),
      })
      renderResourcePolicySummary(res.active)
      toast('并发限制已更新并生效', 'success')
    } catch (err) { toast(err, 'error') }
  })

  // Reader Chapters edit & auto-regenerate events
  $('readerEditChaptersBtn')?.addEventListener('click', () => {
    if (!state.currentSession) return
    state.editingChapters = !state.editingChapters
    renderReaderChapters(state.currentSession)
  })
  $('readerAddChapterBtn')?.addEventListener('click', () => {
    const rows = $('readerChaptersEditRows')
    if (rows) rows.append(createChapterEditRow('00:00', ''))
  })
  $('readerCancelChaptersBtn')?.addEventListener('click', () => {
    state.editingChapters = false
    if (state.currentSession) renderReaderChapters(state.currentSession)
  })
  $('readerSaveChaptersBtn')?.addEventListener('click', async () => {
    const s = state.currentSession
    if (!s) return
    const items = [...qsa('.chapter-edit-row', $('readerChaptersEditRows'))].map(row => ({
      startTime: row.querySelector('.chapter-edit-time')?.value.trim() || '00:00',
      title: row.querySelector('.chapter-edit-title')?.value.trim() || '',
    })).filter(x => x.title)
    try {
      const res = await api('session/chapters-save', {sessionId: s.session_id, chapters: items})
      s.chapters = res.chapters || []
      s.chaptersMeta = {source: res.source || 'manual', updatedAt: res.updatedAt, warnings: res.warnings || []}
      state.editingChapters = false
      renderReaderChapters(s)
      toast('课程章节已保存', 'success')
    } catch (err) { toast(err, 'error') }
  })
  $('readerAutoChaptersBtn')?.addEventListener('click', async () => {
    const s = state.currentSession
    if (!s) return
    try {
      const res = await api('session/chapters-auto', {sessionId: s.session_id})
      s.chapters = res.chapters || []
      s.chaptersMeta = {source: res.source || 'rules', updatedAt: res.updatedAt, warnings: res.warnings || []}
      state.editingChapters = false
      renderReaderChapters(s)
      toast(`已重新划分 ${s.chapters.length} 个章节`, 'success')
    } catch (err) { toast(err, 'error') }
  })

  // Reader Local Video Player & Filter Restore events
  $('readerToggleVideoBtn').addEventListener('click', () => {
    if (state.readerVideoOpen) return closeReaderVideo()
    state.readerVideoOpen = true
    if (state.currentSession) renderReaderVideoPlayer(state.currentSession)
  })
  $('readerCollapseVideoBtn').addEventListener('click', closeReaderVideo)
  $('readerSplitToggleBtn').addEventListener('click', () => {
    setFloating(!state.readerFloating)
    if (!state.readerFloating) {
      setReaderLayout(!$('readerTocPanel').hidden, false, false)
      window.scrollTo(0, 0)
    }
  })
  $('readerVideoRate').addEventListener('change', e => {
    $('readerVideo').playbackRate = Number(e.target.value) || 1
  })
  $('readerVideo').addEventListener('timeupdate', e => {
    if (e.target.dataset.sid === state.currentSession?.session_id) syncReaderWithVideoTime(e.target.currentTime || 0)
  })
  $('readerRelinkVideoBtn').addEventListener('click', async () => {
    const s = state.currentSession
    if (!s) return
    const filePath = $('readerRelinkPathInput').value.trim()
    if (!filePath) return toast('请输入本地 MP4 文件完整路径', 'warning')
    try {
      await api('session/media-link', {sessionId: s.session_id, filePath})
      $('readerRelinkPathInput').value = ''
      toast('本地视频已重新关联', 'success')
      await openSessionData(s.session_id)
      state.readerVideoOpen = true
      renderReader()
    } catch (err) { toast(err, 'error') }
  })
  $('readerRestoreAllFilterBtn').addEventListener('click', async () => {
    const s = state.currentSession
    if (!s) return
    try {
      await api('session/filter-restore', {sessionId: s.session_id, restoreAll: true})
      toast('已恢复全部被过滤片段', 'success')
      await openSessionData(s.session_id)
      renderReader()
    } catch (err) { toast(err, 'error') }
  })
  $('readerReprocessBtn').addEventListener('click', async () => {
    const s = state.currentSession
    if (!s) return
    try {
      await api('offline-reprocess', {
        sessionId: s.session_id,
        course: s.course,
        mode: 'full_multimedia',
        templateId: s.note?.intelligence?.template_id || s.templateId || suggestedTemplate(s.course).id,
        ...destinationPayload(),
      })
      toast(`已发起增量重算：《${s.course}》（将自动复用已有有效缓存）`, 'success')
      navigate('tasks')
      await pollNow()
    } catch (err) { toast(err, 'error') }
  })

  // Storage Detail & Cleanup actions
  $('refreshStorageDetailBtn').addEventListener('click', loadStorageDetail)
  $('cleanAllCacheBtn')?.addEventListener('click', runOneClickCacheCleanup)
  $('cleanTempFilesBtn').addEventListener('click', async () => {
    try {
      const res = await api('storage-clean-temp')
      toast(`已清理 ${res.filesRemoved} 个临时文件，释放 ${formatBytes(res.bytesFreed)}`, 'success')
      await loadStorageDetail()
    } catch (err) { toast(err, 'error') }
  })
  $('cleanAudioCacheBtn').addEventListener('click', () => {
    openConfirmModal(
      '确认清理可再生音频缓存？',
      '将清理非活跃课程的 WAV 音频缓存以释放磁盘空间。原始视频、下载视频、逐字稿、PPT 和 AI 笔记均不会受影响。',
      async () => {
        const res = await api('storage-clean-cache', {cleanAudio: true, cleanSlides: false})
        toast(`已清理 ${res.filesRemoved} 个音频缓存，释放 ${formatBytes(res.bytesFreed)}`, 'success')
        await loadStorageDetail()
      },
    )
  })
  $('saveStorageDirBtn').addEventListener('click', async () => {
    try {
      const detail = await api('storage-set-dir', {videosDir: $('storageVideosDirInput').value.trim()})
      state.storageDetail = detail
      renderStorageStats(detail)
      toast('资料保存目录已更新', 'success')
    } catch (err) { toast(err, 'error') }
  })

  $('dashViewAllLib').addEventListener('click', () => navigate('library'))
  $('clearCompletedTasksBtn')?.addEventListener('click', async () => {
    try {
      const res = await api('offline-task-clear-completed')
      toast(`已清除 ${res.removed || 0} 条已完成任务`)
      await pollNow()
    } catch (err) { toast(err, 'error') }
  })
  $('offLocalPathInput').addEventListener('input', e => {
    prefill('off', cleanCourseName(e.target.value.split(/[;；\n]/)[0].trim(), true))
  })
  for (const prefix of ['off', 'task']) {
    $(prefix + 'Course').addEventListener('input', e => {
      e.target.dataset.manual = e.target.value.trim() ? '1' : ''
      updateCourseTemplate(prefix)
    })
    $(prefix + 'Template').addEventListener('change', e => {
      e.target.dataset.manual = '1'
      updateCourseTemplate(prefix)
    })
    $(prefix + 'Preset').addEventListener('change', e => { e.target.dataset.manual = '1' })
  }
  $('taskAutoGen')?.addEventListener('change', () => updatePrivacyHints())
  $('taskBrowserTab')?.addEventListener('change', e => {
    state.selectedTab = e.target.value
    state.userPickedTab = Boolean(state.selectedTab)
    syncCourseNameFromTab(state.selectedTab)
    syncActionButtons()
  })

  const openBrowserFn = async () => {
    try {
      const res = await api('browser-open')
      state.selectedTab = ''
      state.userPickedTab = false
      renderTabs(res)
      toast('专用浏览器已打开，请在窗口中登录并打开录播课')
    } catch (err) { toast(err, 'error') }
  }
  $('taskBrowserOpen')?.addEventListener('click', openBrowserFn)
  $('taskRefreshTabs')?.addEventListener('click', async () => {
    try {
      renderTabs(await api('browser-tabs'))
      toast('已刷新标签页列表')
    } catch (err) { toast(err, 'error') }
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
      const course = $('taskCourse').value.trim() || cleanCourseName(state.tabMap.get(tabId)?.title) || '课堂实录'
      await api('browser-start', {
        course,
        preset: $('taskPreset').value,
        templateId: $('taskTemplate').value,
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
  $('importCourse').addEventListener('input', e => {
    e.target.dataset.manual = e.target.value.trim() ? '1' : ''
  })
  $('taskLocalMp4Btn').addEventListener('click', () => {
    $('taskFileInput').click()
  })
  $('taskFileInput').addEventListener('change', () => {
    const f = $('taskFileInput').files[0]
    $('taskFileInput').value = ''
    if (!f) return
    if (!$('importCourse').dataset.manual) $('importCourse').value = cleanCourseName(f.name, true)
    doImportVideo($('importCourse').value, $('importPreset').value, f, null)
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
  $('libSearchInput').addEventListener('keydown', e => { if (!e.isComposing && e.key === 'Enter') runFullTextSearch() })
  $('libClearSearchBtn').addEventListener('click', () => {
    $('libSearchInput').value = ''
    runFullTextSearch()
  })
  $('toggleFilters').addEventListener('click', () => {
    const filters = $('libraryFilters')
    filters.hidden = !filters.hidden
    $('toggleFilters').setAttribute('aria-expanded', String(!filters.hidden))
  })
  for (const chip of qsa('#libFieldChips .chip')) {
    chip.setAttribute('aria-pressed', String(chip.classList.contains('active')))
    chip.addEventListener('click', () => {
      for (const c of qsa('#libFieldChips .chip')) {
        c.classList.toggle('active', chip === c)
        c.setAttribute('aria-pressed', String(chip === c))
      }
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
  $('dismissDashVoice').addEventListener('click', dismissDashboardVoiceWarning)
  bindReaderLayout()
  bindReaderViewport()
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
  for (const id of ['readerEditMetaBtn', 'editorRenameBtn']) {
    $(id).addEventListener('click', () => state.currentSession && openMetadataModal(state.currentSession))
  }
  $('readerGenerateBtn').addEventListener('click', () => state.currentSession && openGenerateModal(state.currentSession))
  for (const btn of qsa('#inspectorTabs .tab-btn')) {
    btn.addEventListener('click', () => activateInspectorTab(btn.dataset.itab))
  }
  $('transcriptFilterInput').addEventListener('input', () => state.currentSession && renderReaderTranscript(state.currentSession))

  // Editor, Versions, Reference & Export events
  $('editorPickLibBtn').addEventListener('click', () => navigate('library'))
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
    btn.addEventListener('click', () => selectEditorTab(btn.dataset.etab))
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
  $('expMdSessionBtn').addEventListener('click', () => {
    const zip = $('expMdZip') ? $('expMdZip').checked : true
    runBackendExport('markdown_session', {zip, singleFile: !zip, includeFrontMatter: $('expFrontMatter').checked})
  })
  $('expMdCourseBtn').addEventListener('click', () => runBackendExport('markdown_course', {zip: true, includeFrontMatter: $('expFrontMatter').checked}))
  $('expSrtBtn')?.addEventListener('click', () => runBackendExport('srt', {timeAxis: $('expTimeAxis')?.value || 'auto'}))
  $('expVttBtn')?.addEventListener('click', () => runBackendExport('vtt', {timeAxis: $('expTimeAxis')?.value || 'auto'}))
  $('expTxtBtn')?.addEventListener('click', () => runBackendExport('transcript_txt', {timeAxis: $('expTimeAxis')?.value || 'auto'}))
  $('expTranscriptMdBtn')?.addEventListener('click', () => runBackendExport('transcript_md', {timeAxis: $('expTimeAxis')?.value || 'auto'}))
  $('expDocxBtn').addEventListener('click', () => runBackendExport('docx'))
  $('expPdfBtn').addEventListener('click', () => runBackendExport('pdf'))
  $('expSlidesPreviewBtn')?.addEventListener('click', () => openSlideDeckModal())
  $('expSlidesOnlyBtn')?.addEventListener('click', () => runBackendExport('slides_pdf', {
    includeNotes: false,
    autoCrop: Boolean($('expSlidesAutoCrop')?.checked),
  }))
  $('expSlidesWithNotesBtn')?.addEventListener('click', () => runBackendExport('slides_pdf', {
    includeNotes: true,
    autoCrop: Boolean($('expSlidesAutoCrop')?.checked),
  }))
  $('expHtmlBtn').addEventListener('click', exportStandaloneHtml)

  // Phase 2: Reference Courseware, Slide Deck Modal, Cross-Session Review Events
  bindPhase2Events()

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
  $('modelSearch').addEventListener('input', renderModels)
  $('setModel').addEventListener('input', syncModelSelection)
  for (const [id, event] of [['setBaseUrl', 'input'], ['setProviderPreset', 'change']]) {
    $(id).addEventListener(event, () => {
      $('setAstraDirectVideo').checked = false
      resetEndpointFields()
    })
  }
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
      const count = setModels(res.models)
      box.textContent = count ? '可搜索并点击选择模型，也可手动填写 ID。' : '接口返回空列表，已保留当前模型 ID，请手动填写或稍后重试。'
    } catch (err) {
      setModels([])
      box.textContent = '获取模型列表失败，已保留当前模型 ID。' + err.message
    }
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
      if (res.models?.length) setModels(res.models)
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
        astraDirectVideo: Boolean($('setAstraDirectVideo')?.checked),
        noteTemplate: $('setNoteTemplate').value,
        chunkStrategy: $('setChunkStrategy').value,
        noteRequirements: $('setNoteRequirements').value,
        profileId: $('profileEdit').value || null,
        profileName: $('profileName').value.trim(),
        notePrices: state.editPrices,
      })
      $('offUseAstraVideo').checked = false
      applyInitPayload(res)
      updateOfflineModeUI()
      renderSettingsView()
      toast('设置已保存', 'success')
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
        el('div', {className: 'inline-bar mt-12'}, [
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
  $('checkUpdateBtn')?.addEventListener('click', () => runUpdateCheck(false))
  $('applyUpdateBtn')?.addEventListener('click', startSelfUpdateFlow)
  $('updateSkipVerBtn')?.addEventListener('click', () => {
    const tag = state.updateInfo?.latest?.tag
    if (tag) {
      try { localStorage.setItem('lectureDeskSkippedTag', tag) } catch {}
    }
    $('modalUpdateNotice')?.close()
  })
  $('updateModalNowBtn')?.addEventListener('click', () => {
    $('modalUpdateNotice')?.close()
    navigate('settings')
    activateSettingsTab('diagnostics')
    startSelfUpdateFlow()
  })
  $('cancelUpdateBtn')?.addEventListener('click', async () => {
    try {
      const st = await api('update-cancel')
      if (state.updatePollTimer) {
        clearInterval(state.updatePollTimer)
        state.updatePollTimer = null
      }
      renderUpdateStatus(st)
      toast('已取消更新下载', 'info')
    } catch (err) { toast(err, 'error') }
  })
  $('prefCheckUpdateStartup')?.addEventListener('change', async e => {
    try {
      const res = await api('preferences', {checkUpdatesOnStartup: e.target.checked})
      state.preferences = res.preferences
      toast(e.target.checked ? '已开启启动时自动检查更新' : '已关闭启动时自动检查更新')
    } catch (err) { toast(err, 'error') }
  })
  $('prefIncludePrerelease')?.addEventListener('change', async e => {
    try {
      const res = await api('preferences', {includePrereleaseUpdates: e.target.checked})
      state.preferences = res.preferences
    } catch (err) { toast(err, 'error') }
  })

  // Modal Forms: Generate, Metadata, Conflict, Confirm, Onboarding
  $('generateForm').addEventListener('submit', async e => {
    e.preventDefault()
    if (!state.genTarget) return
    const cfg = profileById($('genProfile').value)
    if (!cfg) return
    const useAstra = Boolean(cfg?.astraDirectVideo && $('genUseAstraVideo')?.checked)
    const confirmedAstra = Boolean($('genAstraUploadConfirm')?.checked)
    if (useAstra && !confirmedAstra) {
      toast('请先勾选确认上传本地视频授权，或取消勾选以使用原有本地逐字稿流程（本地视频未上传）', 'warning')
      return
    }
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
        ...(useAstra ? {
          directVideo: true,
          directVideoConfirmed: true,
          directVideoConsent: {
            baseURL: cfg.baseURL,
            model: cfg.model,
            fileName: state.genTarget.media?.fileName || '',
            sizeBytes: Number(state.genTarget.media?.sizeBytes || 0),
            fingerprint: state.genTarget.media?.fingerprint || '',
          },
        } : {}),
        profileId: cfg.id,
        ...destinationPayload(cfg),
      })
      toast(
        useAstra
          ? `已开始 GPT-6.3 Astra 直接视频笔记生成：《${state.genTarget.course}》，可在任务中心查看进度或取消`
          : `已开始后台生成《${state.genTarget.course}》笔记，可在任务中心查看实时进度`,
        'success',
      )
      navigate('tasks')
      await pollNow()
    } catch (err) { toast(err, 'error') }
  })

  $('metadataForm').addEventListener('submit', async e => {
    e.preventDefault()
    if (!state.metaTargetSid) return
    try {
      const tags = $('metaTags').value.split(/[,，;；]/).map(s => s.trim()).filter(Boolean)
      const sid = state.metaTargetSid
      const course = $('metaCourse').value.trim()
      if (!course || course.includes('/')) {
        $('metaCourse').setCustomValidity('请填写课程名称，不能包含斜线 /')
        $('metaCourse').reportValidity()
        $('metaCourse').setCustomValidity('')
        return
      }
      const renamed = course !== $('metaCourse').defaultValue
      const updated = await api('library/metadata', {
        sessionId: sid,
        ...(renamed ? {course} : {}),
        semester: $('metaSemester').value.trim() || null,
        teacher: $('metaTeacher').value.trim() || null,
        week: $('metaWeek').value.trim() || null,
        section: $('metaSection').value.trim() || null,
        tags,
        favorite: $('metaFavorite').checked,
      })
      $('modalMetadata').close()
      toast(renamed ? '课程已改名' : '课程信息已更新', 'success')
      if (state.currentSession?.session_id === sid) {
        // Keep local editor drafts and playback position intact.
        for (const key of ['course', 'semester', 'teacher', 'week', 'section', 'tags', 'favorite']) {
          state.currentSession[key] = updated[key]
        }
        $('editorCourseTitle').textContent = updated.course
        if (state.view === 'reader') renderReader()
      }
      await refreshLibrary()
      if (!$('libSearchResultsPanel').hidden) await runFullTextSearch()
    } catch (err) {
      if (!$('modalMetadata').open) return toast(err, 'error')
      $('metaError').textContent = err.message
      $('metaError').hidden = false
    }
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
      const saved = await api('settings', {baseURL, apiKey, model, astraDirectVideo: false, offlineOnly: false})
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

  // Terminal Teaching Evaluation handlers
  $('evalWechatStartBtn').addEventListener('click', async () => {
    try {
      const res = await api('eval-capture-start')
      renderEvalState(res)
      startEvalCapturePoll()
      toast('请在 PC 微信中打开学校小程序以完成登录', 'info')
    } catch (err) {
      toast(err, 'error')
      $('evalStatusBox').textContent = err.message
    }
  })
  $('evalWechatStopBtn').addEventListener('click', async () => {
    stopEvalCapturePoll()
    try {
      renderEvalState(await api('eval-capture-stop'))
    } catch (err) { toast(err, 'error') }
  })
  $('evalFetchBtn').addEventListener('click', async () => {
    try {
      const res = await api('eval-tasks', {})
      renderEvalState(res)
      toast(`已刷新 ${res.tasks?.length || 0} 门待评课程`, 'success')
    } catch (err) {
      $('evalStatusBox').textContent = err.message
      toast(err, 'error')
    }
  })
  $('evalSelectAllBtn').addEventListener('click', () => {
    const boxes = [...$('evalTaskList').querySelectorAll('input[type=checkbox]:not(:disabled)')]
    if (!boxes.length) return
    const allChecked = boxes.every(b => b.checked)
    for (const b of boxes) b.checked = !allChecked
    syncEvalSubmitBtn()
  })
  $('evalSubmitBtn').addEventListener('click', () => {
    const taskIds = [...$('evalTaskList').querySelectorAll('input[type=checkbox]:checked:not(:disabled)')].map(b => b.value)
    if (!taskIds.length) return toast('请至少选择一门待评课程', 'warning')
    const midScore = $('evalModeSelect').value === 'mid'
    const modeLabel = midScore ? '97 分档（免强制评语）' : '100 分（附评语）'
    openConfirmModal(
      '确认提交期末评教',
      `将以「${modeLabel}」提交选中的 ${taskIds.length} 门期末评教。确认继续？`,
      async () => {
        state.evalSubmitting = true
        syncEvalSubmitBtn()
        try {
          const res = await api('eval-submit', {
            activityId: state.evalState?.activityId || '',
            taskIds,
            comment: $('evalCommentInput').value.trim(),
            midScore,
          })
          const map = new Map((res.results || []).map(r => [r.taskId, r]))
          renderEvalState(state.evalState, map)
          const summary = `提交完成：成功 ${res.succeeded} 门，失败 ${res.failed} 门`
          $('evalStatusBox').textContent = summary
          toast(summary, res.failed ? 'warning' : 'success')
        } catch (err) {
          $('evalStatusBox').textContent = err.message
          toast(err, 'error')
        } finally {
          state.evalSubmitting = false
          syncEvalSubmitBtn()
        }
      },
    )
  })

  // In-class Teaching Evaluation handlers
  $('inclassFetchBtn').addEventListener('click', async () => {
    try {
      const res = await api('eval-inclass-tasks', {})
      renderEvalState(res)
      const openCount = res.inclassOpen?.length || 0
      const box = $('inclassStatusBox')
      box.hidden = false
      box.textContent = openCount
        ? `发现 ${openCount} 条进行中的随堂评教（历史总计 ${res.inclassTotal || 0} 条）。`
        : `当前没有开放中的随堂评教（历史记录 ${res.inclassTotal || 0} 条均已结束或已完成）。`
      toast(box.textContent, openCount ? 'success' : 'info')
    } catch (err) {
      $('inclassStatusBox').hidden = false
      $('inclassStatusBox').textContent = err.message
      toast(err, 'error')
    }
  })
  $('inclassSelectAllBtn').addEventListener('click', () => {
    const boxes = [...$('inclassTaskList').querySelectorAll('input[type=checkbox]:not(:disabled)')]
    if (!boxes.length) return
    const allChecked = boxes.every(b => b.checked)
    for (const b of boxes) b.checked = !allChecked
    syncInclassSubmitBtn()
  })
  $('inclassSubmitBtn').addEventListener('click', () => {
    const eventIds = [...$('inclassTaskList').querySelectorAll('input[type=checkbox]:checked:not(:disabled)')].map(b => b.value)
    if (!eventIds.length) return toast('请至少选择一条随堂评教', 'warning')
    const stars = Number($('inclassStarsSelect').value || 5)
    openConfirmModal(
      '确认提交随堂评教',
      `将以「${stars} 星」自动提交选中的 ${eventIds.length} 条随堂评教。确认继续？`,
      async () => {
        state.inclassSubmitting = true
        syncInclassSubmitBtn()
        try {
          const res = await api('eval-inclass-submit', {
            eventIds,
            stars,
            comment: $('inclassCommentInput').value.trim(),
            selectGoodTags: Boolean($('inclassGoodTagsCheck').checked),
          })
          const map = new Map((res.results || []).map(r => [r.eventId, r]))
          renderEvalState(state.evalState, new Map(), map)
          const msg = `随堂评教完成：成功 ${res.succeeded} 条，失败 ${res.failed} 条`
          $('inclassStatusBox').hidden = false
          $('inclassStatusBox').textContent = msg
          toast(msg, res.failed ? 'warning' : 'success')
        } catch (err) {
          $('inclassStatusBox').hidden = false
          $('inclassStatusBox').textContent = err.message
          toast(err, 'error')
        } finally {
          state.inclassSubmitting = false
          syncInclassSubmitBtn()
        }
      },
    )
  })
  $('inclassCodeSubmitBtn').addEventListener('click', async () => {
    const code = $('inclassDynamicCodeInput').value.trim()
    if (!code) return toast('请输入课堂随堂评教动态码', 'warning')
    const stars = Number($('inclassStarsSelect').value || 5)
    $('inclassCodeSubmitBtn').disabled = true
    try {
      const res = await api('eval-inclass-code', {
        dynamicCode: code,
        stars,
        comment: $('inclassCommentInput').value.trim(),
        selectGoodTags: Boolean($('inclassGoodTagsCheck').checked),
      })
      const label = [res.courseName, res.creatorName].filter(Boolean).join(' · ')
      const msg = label ? `${label}：${res.message}` : res.message
      $('inclassStatusBox').hidden = false
      $('inclassStatusBox').textContent = msg
      toast(msg, res.ok ? 'success' : 'error')
      if (res.ok) $('inclassDynamicCodeInput').value = ''
    } catch (err) {
      $('inclassStatusBox').hidden = false
      $('inclassStatusBox').textContent = err.message
      toast(err, 'error')
    } finally {
      $('inclassCodeSubmitBtn').disabled = false
    }
  })
  $('inclassAutoStartBtn').addEventListener('click', async () => {
    try {
      const res = await api('eval-inclass-auto-start', {
        intervalSec: Number($('inclassAutoIntervalSelect').value || 60),
        stars: Number($('inclassStarsSelect').value || 5),
        comment: $('inclassCommentInput').value.trim(),
        selectGoodTags: Boolean($('inclassGoodTagsCheck').checked),
      })
      renderEvalState(res)
      startEvalCapturePoll()
      toast('已开启随堂评教定时自动监控', 'success')
    } catch (err) {
      $('inclassStatusBox').hidden = false
      $('inclassStatusBox').textContent = err.message
      toast(err, 'error')
    }
  })
  $('inclassAutoStopBtn').addEventListener('click', async () => {
    try {
      const res = await api('eval-inclass-auto-stop', {})
      renderEvalState(res)
      if (!res.captureRunning && !res.autoInclassRunning) stopEvalCapturePoll()
      toast('已停止随堂定时监控', 'info')
    } catch (err) {
      toast(err, 'error')
    }
  })
}

function activateSettingsTab(name) {
  for (const b of qsa('#settingsSubNav .snav-item')) {
    b.classList.toggle('active', b.dataset.stab === name)
    b.setAttribute('aria-pressed', String(b.dataset.stab === name))
  }
  for (const p of qsa('.stab-pane')) p.classList.toggle('active', p.id === 'stab-' + name)
  if (name === 'storage') loadStorageDetail().catch(() => {})
}

// ------------------------------------------------------------------
// Phase 2 Helpers: Slide Deck ("提取课件"), Courseware, Cross-Session Review & Cache Cleanup
// ------------------------------------------------------------------
function runOneClickCacheCleanup() {
  openConfirmModal(
    '一键清理本地缓存？',
    '将安全清理临时文件（.tmp/.part）与非活跃课程的可再生 WAV 音频缓存，绝不删除原始视频、逐字稿、PPT、参考课件和笔记。',
    async () => {
      const res = await api('storage-clean-all')
      toast(`已清理 ${res.filesRemoved} 个缓存文件，释放 ${formatBytes(res.bytesFreed)}`, 'success')
      if (state.view === 'settings') await loadStorageDetail().catch(() => {})
    },
  )
}

async function uploadCoursewareFile(file, {sessionId = null, scope = 'matched_only'} = {}) {
  const res = await fetch('/api/courseware-upload', {
    method: 'POST',
    body: file,
    headers: {
      'X-Lecture': '1',
      'X-Courseware': encodeURIComponent(JSON.stringify({fileName: file.name, sessionId, scope})),
    },
  })
  const body = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(body.error || '上传参考课件失败')
  return body
}

function renderReaderCourseware(s) {
  const box = $('readerCoursewarePanel')
  if (!box) return
  box.replaceChildren()
  const cw = s.courseware
  if (!cw) {
    box.append(el('div', {className: 'inline-bar'}, [
      el('span', {className: 'hint-inline flex-1', text: '尚未附加原始参考课件（PDF / PPTX / TXT / MD）'}),
      el('button', {
        type: 'button',
        className: 'btn-secondary btn-xs',
        text: '上传课件',
        onClick: () => $('editorCoursewareInput')?.click(),
      }),
    ]))
    return
  }
  const match = cw.matching || {}
  const modeLabel = match.mode === 'matched'
    ? `已自动匹配 ${(match.matchedPages || []).length}/${cw.pageCount} 页（置信度 ${Math.round((match.matchedRatio || 0) * 100)}%）`
    : (match.reason || '已作为普通参考资料保存')
  const scopeLabel = cw.scope === 'local_only' ? '仅本地使用（不发给外部 API）' : '仅发送相关片段给 AI'
  const corr = cw.asrCorrection || {}

  box.append(
    el('div', {className: 'inline-bar'}, [
      el('strong', {text: `参考课件：${cw.fileName}`}),
      el('span', {className: 'tag-subtle', text: `${String(cw.format || '').toUpperCase()} · ${cw.pageCount} 页`}),
      el('button', {
        type: 'button',
        className: 'btn-ghost btn-xs ml-auto',
        text: '移除',
        onClick: async () => {
          try {
            await api('session/courseware-remove', {sessionId: s.session_id})
            toast('已移除参考课件')
            await openSessionData(s.session_id)
            renderReader()
          } catch (err) { toast(err, 'error') }
        },
      }),
    ]),
    el('div', {className: 'hint-text mt-4', text: `${modeLabel} · ${scopeLabel}`}),
  )
  if (corr.correctedCount > 0 && Array.isArray(corr.corrections)) {
    const details = el('details', {className: 'mt-8'}, [
      el('summary', {text: `术语辅助纠错建议（${corr.correctedCount} 处，原始逐字稿已单独保留）`}),
      ...corr.corrections.slice(0, 8).map(c => el('div', {className: 'cw-diff-item'}, [
        el('div', {className: 'cw-diff-raw', text: `原始：${c.rawText}`}),
        el('div', {className: 'cw-diff-fixed', text: `纠错：${c.correctedText}`}),
      ])),
    ])
    box.append(details)
  }
}

function renderEditorCoursewareSummary(s) {
  const box = $('editorCoursewareSummary')
  if (!box) return
  if (!s.courseware) {
    box.hidden = true
    return
  }
  box.hidden = false
  const cw = s.courseware
  const match = cw.matching || {}
  const status = match.mode === 'matched'
    ? `已匹配 ${(match.matchedPages || []).length}/${cw.pageCount} 页`
    : '已降级为普通参考资料'
  box.textContent = `已关联参考课件：${cw.fileName}（${cw.pageCount} 页，${status}，术语纠错 ${cw.asrCorrection?.correctedCount || 0} 处；原始逐字稿与纠错结果分别保留）`
}

async function openSlideDeckModal(autoCropOverride = null) {
  const s = state.currentSession
  if (!s) return toast('请先选择一节课程', 'warning')
  const dlg = $('modalSlideDeck')
  if (!dlg) return
  const autoCrop = autoCropOverride != null
    ? Boolean(autoCropOverride)
    : Boolean($('expSlidesAutoCrop')?.checked)
  if ($('deckAutoCropToggle')) $('deckAutoCropToggle').checked = autoCrop
  $('deckStatsLabel').textContent = '正在复用高清关键帧整理课件页面…'
  $('deckPreviewGrid').replaceChildren()
  if (!dlg.open) dlg.showModal()
  try {
    const deck = await api('session/slide-deck', {sessionId: s.session_id, autoCrop})
    state.currentSlideDeck = deck
    renderSlideDeckModal(deck)
  } catch (err) {
    $('deckStatsLabel').textContent = err.message || '整理课件失败'
    toast(err, 'error')
  }
}

function renderSlideDeckModal(deck) {
  const grid = $('deckPreviewGrid')
  grid.replaceChildren()
  const st = deck.stats || {}
  $('deckStatsLabel').textContent = `共保留 ${deck.activeCount}/${deck.keptCount} 页（原帧 ${st.sourceFrames || 0} 张 · 去重 ${st.skippedDuplicate || 0} · 动画合并 ${st.progressiveMerged || 0} · 过滤黑屏/摄像头 ${(st.skippedBlank || 0) + (st.skippedWebcam || 0)}）`
  const slides = deck.slides || []
  if (!slides.length) {
    grid.append(el('p', {className: 'muted-empty', text: '该课程暂无可用 PPT 关键帧（请使用“完整图文模式”或录制模式提取关键帧）。'}))
    return
  }
  slides.forEach((slide, idx) => {
    const isRemoved = Boolean(slide.removed)
    const tags = [
      `第 ${idx + 1} 页 · ${slide.timeLabel || ''}`,
      slide.chapterTitle ? slide.chapterTitle : null,
      slide.revisit ? '跨章节重现' : null,
      slide.cropped ? '已裁剪PPT区域' : null,
    ].filter(Boolean).join(' · ')
    const imgUrl = `${slide.previewUrl}?t=${Date.now()}`
    const card = el('div', {className: `deck-card ${isRemoved ? 'removed' : ''}`}, [
      el('img', {
        src: imgUrl,
        alt: tags,
        loading: 'lazy',
        onClick: () => openLightbox(imgUrl, tags),
      }),
      el('div', {className: 'deck-card-meta'}, [
        el('strong', {text: `第 ${idx + 1} 页 · ${slide.timeLabel || ''}`}),
        slide.chapterTitle ? el('span', {className: 'hint-inline', text: slide.chapterTitle}) : null,
        slide.ocrSnippet ? el('span', {className: 'hint-inline', text: slide.ocrSnippet.slice(0, 60)}) : null,
        el('div', {className: 'inline-bar mt-4'}, [
          slide.revisit ? el('span', {className: 'tag-subtle', text: '重现'}) : null,
          el('button', {
            type: 'button',
            className: isRemoved ? 'btn-secondary btn-xs ml-auto' : 'btn-ghost btn-xs ml-auto',
            text: isRemoved ? '恢复此页' : '移除此页',
            onClick: async () => {
              const nextRemoved = new Set(slides.filter(x => x.removed).map(x => x.id))
              if (isRemoved) nextRemoved.delete(slide.id)
              else nextRemoved.add(slide.id)
              try {
                const updated = await api('session/slide-deck-update', {
                  sessionId: state.currentSession.session_id,
                  removedIds: [...nextRemoved],
                })
                state.currentSlideDeck = updated
                renderSlideDeckModal(updated)
              } catch (err) { toast(err, 'error') }
            },
          }),
        ]),
      ]),
    ])
    grid.append(card)
  })
}

async function openCourseReviewModal() {
  const sids = [...state.selectedSessionIds]
  if (!sids.length) return toast('请先在课程资料库勾选同一门课程的课次', 'warning')
  const dlg = $('modalCourseReview')
  if (!dlg) return
  $('reviewEstimateBox').textContent = '正在统计已选课次与预计调用量…'
  $('reviewSessionsList').replaceChildren()
  $('reviewReuseRow').hidden = true
  state.currentReviewEstimate = null
  dlg.showModal()
  try {
    const est = await api('library/review-estimate', {
      sessionIds: sids,
      userRequirements: $('reviewUserReq')?.value.trim() || '',
    })
    state.currentReviewEstimate = est
    $('reviewModalTitle').textContent = `生成《${est.course}》期末复习总结`
    const costText = est.estimatedCost != null
      ? `预计费用约 ${est.estimatedCost} ${est.currency || 'CNY'}`
      : (est.costUnknownReason || '费用无法估算')
    $('reviewEstimateBox').textContent =
      `已选 ${est.sessionCount} 节课（命中增量缓存 ${est.cachedSessions} 节，新增整理 ${est.newSessions} 节）· ` +
      `预计调用 ${est.estimatedRequests} 次请求（约 ${est.estimatedTotalTokens} tokens）· ${costText}`
    $('reviewSessionsList').replaceChildren(
      ...(est.sessions || []).map(item => el('span', {
        className: 'file-chip',
        text: `${item.label}${item.cached ? ' · 复用缓存' : ''}`,
      })),
    )
    if (est.canReusePreviousReview && est.previousReviewSessionId) {
      $('reviewReuseRow').hidden = false
      $('reviewUpdatePrevCheck').checked = true
    }
  } catch (err) {
    $('reviewEstimateBox').textContent = err.message || '估算失败'
    toast(err, 'error')
  }
}

async function runCourseReviewGeneration(offlineOnly) {
  const sids = [...state.selectedSessionIds]
  if (!sids.length) return
  const est = state.currentReviewEstimate
  const updatePrevId = (est?.canReusePreviousReview && $('reviewUpdatePrevCheck')?.checked)
    ? est.previousReviewSessionId
    : null
  const btnAi = $('reviewRunAiBtn')
  const btnOff = $('reviewRunOfflineBtn')
  btnAi.disabled = true
  btnOff.disabled = true
  try {
    toast(offlineOnly ? '正在本地汇编期末复习资料…' : '正在生成跨课次期末复习总结…')
    const res = await api('library/review-generate', {
      sessionIds: sids,
      offlineOnly,
      userRequirements: $('reviewUserReq')?.value.trim() || '',
      updateExistingReviewId: updatePrevId,
      ...(offlineOnly ? {} : destinationPayload()),
    })
    $('modalCourseReview').close()
    state.selectedSessionIds.clear()
    await refreshLibrary()
    toast(`复习总结已生成：《${res.course}》（复用缓存 ${res.reusedSessions} 节）`, 'success')
    await openSessionInReader(res.sessionId)
  } catch (err) {
    toast(err, 'error')
  } finally {
    btnAi.disabled = false
    btnOff.disabled = false
  }
}

function clearStagedCoursewareUI() {
  state.stagedCourseware = null
  if ($('offCoursewareStatus')) {
    $('offCoursewareStatus').textContent = 'PDF、PPTX、TXT 或 Markdown'
  }
  if ($('offClearCoursewareBtn')) $('offClearCoursewareBtn').hidden = true
}

function bindPhase2Events() {
  // Workbench: Optional Reference Courseware attachment
  $('offPickCoursewareBtn')?.addEventListener('click', () => $('offCoursewareInput')?.click())
  $('offCoursewareInput')?.addEventListener('change', async e => {
    const file = e.target.files?.[0]
    if (!file) return
    $('offCoursewareStatus').textContent = `正在解析参考课件 ${file.name}…`
    try {
      const scope = $('offCoursewareScope')?.value || 'matched_only'
      const res = await uploadCoursewareFile(file, {scope})
      state.stagedCourseware = res
      $('offCoursewareStatus').textContent = `已附加参考课件：${res.fileName}（${res.pageCount} 页 · 术语 ${res.glossaryCount} 个）`
      $('offClearCoursewareBtn').hidden = false
      toast(`参考课件已就绪：${res.fileName}`, 'success')
    } catch (err) {
      state.stagedCourseware = null
      $('offCoursewareStatus').textContent = 'PDF、PPTX、TXT 或 Markdown'
      $('offClearCoursewareBtn').hidden = true
      toast(err, 'error')
    } finally {
      e.target.value = ''
    }
  })
  $('offClearCoursewareBtn')?.addEventListener('click', clearStagedCoursewareUI)

  // Editor & Reader: attach reference courseware to an existing session
  $('editorAttachCoursewareBtn')?.addEventListener('click', () => $('editorCoursewareInput')?.click())
  $('editorCoursewareInput')?.addEventListener('change', async e => {
    const file = e.target.files?.[0]
    const s = state.currentSession
    if (!file || !s) return
    try {
      toast(`正在上传并匹配参考课件：${file.name}…`)
      await uploadCoursewareFile(file, {sessionId: s.session_id, scope: 'matched_only'})
      toast(`参考课件已关联并完成页码/术语匹配`, 'success')
      await openSessionData(s.session_id)
      renderReader()
      renderEditor()
    } catch (err) { toast(err, 'error') }
    finally { e.target.value = '' }
  })

  // Reader & Slide Deck Modal ("提取课件")
  $('readerOpenSlideDeckBtn')?.addEventListener('click', () => openSlideDeckModal())
  $('deckAutoCropToggle')?.addEventListener('change', e => {
    if ($('expSlidesAutoCrop')) $('expSlidesAutoCrop').checked = e.target.checked
    openSlideDeckModal(e.target.checked)
  })
  $('deckRestoreAllBtn')?.addEventListener('click', async () => {
    if (!state.currentSession) return
    try {
      const updated = await api('session/slide-deck-update', {
        sessionId: state.currentSession.session_id,
        restoreAll: true,
      })
      state.currentSlideDeck = updated
      renderSlideDeckModal(updated)
      toast('已恢复全部课件页面', 'success')
    } catch (err) { toast(err, 'error') }
  })
  $('deckExportOnlyBtn')?.addEventListener('click', async () => {
    const autoCrop = Boolean($('deckAutoCropToggle')?.checked)
    await runBackendExport('slides_pdf', {includeNotes: false, autoCrop})
  })
  $('deckExportWithNotesBtn')?.addEventListener('click', async () => {
    const autoCrop = Boolean($('deckAutoCropToggle')?.checked)
    await runBackendExport('slides_pdf', {includeNotes: true, autoCrop})
  })

  // Library: Multi-select & Cross-Session Final Review ("生成复习总结")
  $('libSelectSameCourseBtn')?.addEventListener('click', () => {
    const firstId = [...state.selectedSessionIds][0]
    const first = state.sessions.find(x => x.session_id === firstId)
    if (!first) return
    for (const s of state.sessions) {
      if (s.source_type !== 'course_review' && s.course === first.course) {
        state.selectedSessionIds.add(s.session_id)
      }
    }
    renderLibraryList()
  })
  $('libClearSelectBtn')?.addEventListener('click', () => {
    state.selectedSessionIds.clear()
    renderLibraryList()
  })
  $('libBatchDeleteBtn')?.addEventListener('click', () => {
    const ids = [...state.selectedSessionIds]
    if (!ids.length) return
    openConfirmModal(
      '批量移入回收站',
      `确认将选中的 ${ids.length} 节课程资料移入回收站？稍后仍可在回收站还原。`,
      async () => {
        for (const sid of ids) {
          await api('library/delete', {sessionId: sid})
          if (state.currentSession?.session_id === sid) state.currentSession = null
        }
        state.selectedSessionIds.clear()
        toast(`已将 ${ids.length} 节课程移入回收站`)
        await refreshLibrary()
      },
    )
  })
  $('libGenReviewBtn')?.addEventListener('click', openCourseReviewModal)
  $('reviewRunAiBtn')?.addEventListener('click', () => runCourseReviewGeneration(false))
  $('reviewRunOfflineBtn')?.addEventListener('click', () => runCourseReviewGeneration(true))
}

function renderUpdateStatus(st) {
  const box = $('updateStatusBox')
  const applyBtn = $('applyUpdateBtn')
  const cancelBtn = $('cancelUpdateBtn')
  if (!st || !box) return
  const active = st.stage === 'checking' || st.stage === 'downloading' || st.stage === 'verifying'
  if (cancelBtn) cancelBtn.hidden = !active
  if (applyBtn) {
    applyBtn.disabled = active || st.stage === 'applying'
    if (st.stage === 'verified' && st.canApply) {
      applyBtn.hidden = false
      applyBtn.textContent = `立即安装 ${st.tag || ''} 并重启`
    } else if (!active && state.updateInfo?.hasUpdate && state.updateInfo?.canSelfUpdate) {
      applyBtn.hidden = false
      applyBtn.textContent = `一键更新至 ${state.updateInfo.latest?.tag || ''} 并重启`
    }
  }
  box.hidden = false
  const text = st.message || '正在处理更新…'
  const shaNote = st.sha256 ? `（SHA-256: ${st.sha256.slice(0, 12)}…）` : ''
  box.replaceChildren(el('span', {text: `${text}${shaNote}`}))
}

async function applyVerifiedUpdateNow() {
  try {
    const res = await api('update-apply')
    const box = $('updateStatusBox')
    const applyBtn = $('applyUpdateBtn')
    const cancelBtn = $('cancelUpdateBtn')
    if (applyBtn) applyBtn.disabled = true
    if (cancelBtn) cancelBtn.hidden = true
    if (box) {
      box.hidden = false
      box.replaceChildren(el('span', {text: res.message || '正在安装更新并重启新版，请稍候 5–15 秒后刷新页面…'}))
    }
    toast(res.message || '正在安装更新并重启…', 'info')
  } catch (err) {
    toast(err, 'error')
    renderUpdateStatus({stage: 'failed', canApply: false, message: err.message})
  }
}

async function startSelfUpdateFlow() {
  const info = state.updateInfo
  if (!info?.hasUpdate || !info?.canSelfUpdate) {
    return toast(info?.selfUpdateHint || '当前版本暂不支持应用内自动更新', 'warning')
  }
  if (state.status?.recordingState === 'recording' || state.offlineTasks?.some(t => t.status === 'running')) {
    return toast('请先停止当前录制或等待离线任务完成后再更新', 'warning')
  }
  try {
    const st = await api('update-status')
    if (st.stage === 'verified' && st.canApply && st.version === info.latest?.version) {
      openConfirmModal(
        '安装并重启拾课',
        `${st.assetName} 已完成 SHA-256 校验（${st.sha256?.slice(0, 16)}…）。确认立即关闭当前窗口、安装 ${info.latest?.tag} 并自动重启吗？`,
        () => applyVerifiedUpdateNow(),
      )
      return
    }
  } catch {}

  const sizeText = info.updateAsset?.size ? `（约 ${formatBytes(info.updateAsset.size)}）` : ''
  const includePrerelease = Boolean($('prefIncludePrerelease')?.checked || state.preferences.includePrereleaseUpdates)
  openConfirmModal(
    `一键更新至 ${info.latest?.tag || ''}`,
    `${info.selfUpdateHint || ''}\n\n目标文件：${info.updateAsset?.name || ''}${sizeText}\n下载完成后会先校验 SHA-256，校验通过后自动安装并重启，保留现有笔记与模型。确认继续？`,
    async () => {
      try {
        const initSt = await api('update-download', {includePrerelease})
        renderUpdateStatus(initSt)
        if (state.updatePollTimer) clearInterval(state.updatePollTimer)
        state.updatePollTimer = setInterval(async () => {
          try {
            const cur = await api('update-status')
            renderUpdateStatus(cur)
            if (cur.stage === 'verified' && cur.canApply) {
              clearInterval(state.updatePollTimer)
              state.updatePollTimer = null
              await applyVerifiedUpdateNow()
            } else if (cur.stage === 'failed' || cur.stage === 'cancelled' || cur.stage === 'idle') {
              clearInterval(state.updatePollTimer)
              state.updatePollTimer = null
              if (cur.stage === 'failed' && cur.message) toast(cur.message, 'error')
            }
          } catch {
            clearInterval(state.updatePollTimer)
            state.updatePollTimer = null
          }
        }, 500)
      } catch (err) {
        toast(err, 'error')
      }
    },
  )
}

function openUpdateNoticeModal(res) {
  const modal = $('modalUpdateNotice')
  if (!modal || !res?.hasUpdate || !res.latest) return
  const latest = res.latest
  $('updateModalTitle').textContent = `发现新版本 ${latest.tag || ''}`
  $('updateModalSubtitle').textContent = `当前版本 v${res.currentVersion || ''} → 最新版本 ${latest.tag || ''}`
  $('updateModalHint').textContent = res.selfUpdateHint || res.message || ''
  const notesBox = $('updateModalNotes')
  if (notesBox) {
    if (latest.notes) {
      notesBox.hidden = false
      notesBox.textContent = latest.notes
    } else {
      notesBox.hidden = true
    }
  }
  const relLink = $('updateModalReleasesLink')
  if (relLink && res.releasesUrl) relLink.href = res.releasesUrl
  const nowBtn = $('updateModalNowBtn')
  if (nowBtn) {
    const canAuto = Boolean(res.canSelfUpdate && res.updateAsset)
    nowBtn.hidden = !canAuto
    nowBtn.textContent = `立即一键更新至 ${latest.tag || ''} 并重启`
  }
  modal.showModal()
}

async function runUpdateCheck(silent = false) {
  const box = $('updateStatusBox')
  const logBox = $('updateChangelogBox')
  const applyBtn = $('applyUpdateBtn')
  if (box && !silent) {
    box.hidden = false
    box.textContent = '正在向 GitHub Releases 检查最新版本…'
  }
  if (logBox && !silent) logBox.hidden = true
  try {
    const includePrerelease = Boolean($('prefIncludePrerelease')?.checked || state.preferences.includePrereleaseUpdates)
    const res = await api('update-check', {includePrerelease})
    state.updateInfo = res
    if (applyBtn) {
      const showApply = Boolean(res.hasUpdate && res.canSelfUpdate && res.updateAsset)
      applyBtn.hidden = !showApply
      applyBtn.disabled = false
      if (showApply) applyBtn.textContent = `一键更新至 ${res.latest?.tag || ''} 并重启`
    }
    if (box) {
      box.hidden = false
      box.replaceChildren(el('span', {text: res.message || '检查完成'}))
      if (res.hasUpdate && res.selfUpdateHint) {
        box.append(el('div', {className: 'hint-text mt-8', text: res.selfUpdateHint}))
      }
      if (res.hasUpdate && res.releasesUrl) {
        box.append(
          document.createTextNode(' '),
          el('a', {
            href: res.releasesUrl,
            target: '_blank',
            rel: 'noopener noreferrer',
            className: 'text-btn',
            text: `前往下载 ${res.latest?.tag || ''}`,
          }),
        )
      }
    }
    if (logBox) {
      if (res.latest?.notes) {
        logBox.hidden = false
        logBox.textContent = `${res.latest.name || res.latest.tag} (${(res.latest.publishedAt || '').slice(0, 10)})\n\n${res.latest.notes}`
      } else {
        logBox.hidden = true
      }
    }
    if (res.updateStatus && ['checking', 'downloading', 'verifying', 'verified'].includes(res.updateStatus.stage)) {
      renderUpdateStatus(res.updateStatus)
    }
    if (silent && res.hasUpdate) {
      let skipped = ''
      try { skipped = localStorage.getItem('lectureDeskSkippedTag') || '' } catch {}
      const latestTag = res.latest?.tag || ''
      if (!state.updatePromptShown && latestTag && latestTag !== skipped && !qs('dialog[open]')) {
        state.updatePromptShown = true
        openUpdateNoticeModal(res)
      } else {
        toast(res.message, 'info')
      }
    } else if (!silent) {
      toast(res.message, res.hasUpdate ? 'info' : (res.ok ? 'success' : 'warning'))
    }
  } catch (err) {
    if (!silent) toast(err, 'error')
  }
}

async function refreshEvalState() {
  const st = await api('eval-state')
  renderEvalState(st)
  if (st.captureRunning || st.autoInclassRunning) startEvalCapturePoll()
  else stopEvalCapturePoll()
  return st
}

function startEvalCapturePoll() {
  if (state.evalPollTimer) return
  state.evalPollTimer = setInterval(() => {
    const needPoll = state.view === 'evaluation' || (state.view === 'dashboard' && state.dashEntry === 'cloud_offline')
    if (!needPoll) return
    api('eval-state').then(st => {
      renderEvalState(st)
      if (!st.captureRunning && !st.autoInclassRunning) stopEvalCapturePoll()
    }).catch(() => stopEvalCapturePoll())
  }, 1500)
}

function stopEvalCapturePoll() {
  if (state.evalPollTimer) {
    clearInterval(state.evalPollTimer)
    state.evalPollTimer = null
  }
}

function syncEvalSubmitBtn() {
  const btn = $('evalSubmitBtn')
  if (!btn) return
  const checked = $('evalTaskList').querySelectorAll('input[type=checkbox]:checked:not(:disabled)').length
  btn.disabled = Boolean(state.evalSubmitting || !state.evalState?.activityId || !checked)
  btn.textContent = state.evalSubmitting
    ? '正在提交评教…'
    : (checked ? `一键提交选中评教 (${checked})` : '一键提交选中评教')
}

function syncInclassSubmitBtn() {
  const btn = $('inclassSubmitBtn')
  if (!btn) return
  const checked = $('inclassTaskList').querySelectorAll('input[type=checkbox]:checked:not(:disabled)').length
  btn.disabled = Boolean(state.inclassSubmitting || !checked)
  btn.textContent = state.inclassSubmitting
    ? '正在提交随堂…'
    : (checked ? `一键提交随堂评教 (${checked})` : '一键提交随堂评教')
}

function renderEvalState(st, resultsMap = new Map(), inclassResultsMap = new Map()) {
  if (!st) return
  const wasLoggedIn = Boolean(state.evalState?.loggedIn)
  state.evalState = st
  renderWxLoginState(st)
  if (st.loggedIn && !wasLoggedIn && !state.wxCourses.length && !state.wxLoading) {
    loadWxCourses().catch(() => {})
  }
  const badge = $('evalAuthBadge')
  if (badge) {
    badge.textContent = st.loggedIn
      ? `已登录 · ${st.userName || st.userId}`
      : (st.captureRunning ? '正在等待微信打开小程序…' : '未登录')
  }
  $('evalWechatStartBtn').disabled = Boolean(st.captureRunning)
  $('evalWechatStopBtn').hidden = !st.captureRunning

  const statusBox = $('evalStatusBox')
  if (st.captureError) {
    statusBox.textContent = st.captureError
  } else if (st.captureMessage) {
    statusBox.textContent = st.captureMessage
  } else if (st.loggedIn) {
    statusBox.textContent = `已登录：${st.userName || st.userId}，共 ${st.tasks?.length || 0} 门待评教课程。`
  }

  const listBox = $('evalTaskList')
  const tasks = st.tasks || []
  listBox.replaceChildren()
  if (!tasks.length) {
    listBox.append(el('p', {className: 'muted-empty', text: '暂无待评教课程。点击上方「微信打开即登录」并在 PC 微信打开学校小程序后将自动显示。'}))
  } else {
    for (const task of tasks) {
      const row = el('div', {className: 'eval-task-row'})
      const label = el('label')
      const cb = document.createElement('input')
      cb.type = 'checkbox'
      cb.value = task.id
      const res = resultsMap.get(task.id)
      cb.checked = !(res && res.ok)
      cb.disabled = Boolean(res && res.ok)
      cb.addEventListener('change', syncEvalSubmitBtn)
      label.append(cb, el('span', {text: `${task.courseName || '未命名课程'} · ${task.teacherName || '未知教师'}`}))
      const metaText = res ? res.message : '待评教'
      row.append(label, el('span', {className: 'eval-task-meta', text: metaText}))
      listBox.append(row)
    }
  }
  syncEvalSubmitBtn()

  const inclassBox = $('inclassTaskList')
  const openItems = st.inclassOpen || []
  inclassBox.replaceChildren()
  if (!openItems.length) {
    inclassBox.append(el('p', {className: 'muted-empty', text: '暂无进行中的随堂评教，可点击「刷新随堂列表」检测或输入动态码提交。'}))
  } else {
    for (const ev of openItems) {
      const row = el('div', {className: 'eval-task-row'})
      const label = el('label')
      const cb = document.createElement('input')
      cb.type = 'checkbox'
      cb.value = ev.id
      const res = inclassResultsMap.get(ev.id)
      cb.checked = !(res && res.ok)
      cb.disabled = Boolean(res && res.ok)
      cb.addEventListener('change', syncInclassSubmitBtn)
      const desc = `${ev.courseName || '未命名课程'} · ${ev.creatorName || '未知教师'}${ev.courseDate ? ' (' + ev.courseDate + ')' : ''}`
      label.append(cb, el('span', {text: desc}))
      const metaText = res ? res.message : '进行中'
      row.append(label, el('span', {className: 'eval-task-meta', text: metaText}))
      inclassBox.append(row)
    }
  }
  syncInclassSubmitBtn()

  const autoRunning = Boolean(st.autoInclassRunning)
  const autoBadge = $('inclassAutoBadge')
  if (autoBadge) {
    autoBadge.textContent = autoRunning ? `监控中 · 每 ${st.autoInclassInterval || 60} 秒` : '未开启'
  }
  if ($('inclassAutoStartBtn')) $('inclassAutoStartBtn').hidden = autoRunning
  if ($('inclassAutoStopBtn')) $('inclassAutoStopBtn').hidden = !autoRunning
  if ($('inclassAutoIntervalSelect')) $('inclassAutoIntervalSelect').disabled = autoRunning
  if (st.autoInclassStatus && $('inclassStatusBox')) {
    $('inclassStatusBox').hidden = false
    $('inclassStatusBox').textContent = st.autoInclassStatus
  }
  const logsBox = $('inclassAutoLogs')
  if (logsBox) {
    const logs = st.autoInclassLogs || []
    logsBox.hidden = !logs.length
    logsBox.replaceChildren(...logs.map(line => el('div', {text: line})))
  }
}

async function boot() {
  for (const selId of ['setProviderPreset', 'onbPreset']) {
    const sel = $(selId)
    for (const [label, url] of Object.entries(PROVIDER_TEMPLATES)) sel.add(new Option(label, url))
  }
  bindEvents()
  try {
    const data = await reloadInit()
    for (const selId of ['taskPreset', 'screenPreset', 'importPreset', 'offPreset']) {
      const sel = $(selId)
      if (!sel) continue
      sel.replaceChildren()
      for (const [id, label] of Object.entries(data.presets || {})) sel.add(new Option(label, id))
      if (selId !== 'screenPreset' && selId !== 'importPreset') sel.value = 'general'
    }
    setDashboardEntry('cloud_offline')
    updateOfflineModeUI()
    state.waitingForLibrary = !data.libraryReady
    pollLoop()
    refreshEvalState().catch(() => {})
    refreshWindows().catch(() => {})
    if (data.libraryReady) await refreshLibrary(true)
    if (state.preferences.checkUpdatesOnStartup) {
      runUpdateCheck(true).catch(() => {})
    }
    if (data.libraryReady) maybeOnboard()
  } catch (err) {
    toast(err, 'error')
  }
}

boot()
