'use strict'
const $ = id => document.getElementById(id)
const form = $('config')
const COURSE_PORTAL_URL = 'https://ylb.cpu.edu.cn/TeachingCenterStudentWeb/index.html#/fullpage/'
const templates = {
  '阿里百炼 DashScope（北京 · 一站式三项全包）': {
    url: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    asrModel: 'qwen3-asr-flash',
    vlModel: 'qwen3-vl-plus',
    textModel: 'qwen-plus'
  },
  '硅基流动 SiliconFlow（一站式 · 语音免费）': {
    url: 'https://api.siliconflow.cn/v1',
    asrModel: 'FunAudioLLM/SenseVoiceSmall',
    vlModel: 'Qwen/Qwen2.5-VL-72B-Instruct',
    textModel: 'deepseek-ai/DeepSeek-V3'
  },
  'OpenAI 官方（一站式）': {
    url: 'https://api.openai.com/v1',
    asrModel: 'whisper-1',
    vlModel: 'gpt-4o-mini',
    textModel: 'gpt-4o-mini'
  },
  'DeepSeek（仅文本，可搭配独立 ASR/VL）': {
    url: 'https://api.deepseek.com/v1',
    asrModel: '',
    vlModel: '',
    textModel: 'deepseek-chat'
  },
  'Ollama': {url: 'http://127.0.0.1:11434/v1'},
  'vLLM': {url: 'http://127.0.0.1:8000/v1'},
  '自定义': {url: ''}
}
let config, presets, region, current, recording = false, globalF9 = false, generating = false, autoGenerating = false
let windowMap = new Map(), tabMap = new Map(), wasRecording = false, wasAutoGenerating = false
let browserOpened = false, pollTick = 0, userEditedCourse = false
const pending = new Set()

async function api(action, data = {}) {
  const r = await fetch('/api/' + action, {
    method: 'POST', headers: {'Content-Type': 'application/json', 'X-Lecture': '1'},
    body: JSON.stringify(data)
  })
  const result = await r.json()
  if (!r.ok) throw Error(result.error || '请求失败，请重新打开控制台')
  return result
}

function notify(error) { $('notice').textContent = error.message || error }
function on(id, fn) {
  $(id).onclick = async () => {
    notify('')
    pending.add(id)
    $(id).disabled = true
    try { await fn() } catch (err) { notify(err) }
    finally { pending.delete(id); $(id).disabled = false; controls() }
  }
}

$('course').addEventListener('input', () => { userEditedCourse = Boolean($('course').value.trim()) })

function fillModelList(id, models, matcher) {
  const list = $(id)
  list.replaceChildren()
  const ranked = [...models].sort((a, b) => Number(matcher.test(b)) - Number(matcher.test(a)))
  for (const name of ranked) {
    const opt = document.createElement('option')
    opt.value = name
    list.append(opt)
  }
}

async function loadModels(silent = false) {
  const btn = $('fetchModels')
  const baseURL = form.elements.baseURL.value.trim()
  const apiKey = form.elements.apiKey.value.trim()
  if (!baseURL) {
    if (!silent) $('warning').textContent = '请先填写 Base URL'
    return
  }
  btn.disabled = true
  if (!silent) $('warning').textContent = '正在拉取模型列表…'
  try {
    const {models} = await api('models', {baseURL, apiKey})
    fillModelList('models-asr', models, /asr|whisper|audio|omni|paraformer|sensevoice/i)
    fillModelList('models-vl', models, /vl|vision|omni|4o|gemini|claude/i)
    fillModelList('models-text', models, /plus|max|chat|mini|flash|turbo|deepseek|qwen/i)
    if (!silent) {
      $('warning').textContent = models.length
        ? `已拉取 ${models.length} 个模型，点击下方输入框即可下拉选择`
        : '服务未返回可用模型，请手动填写模型 ID'
    }
  } catch (err) {
    if (!silent) $('warning').textContent = err.message
  } finally {
    btn.disabled = false
  }
}

for (const [label, item] of Object.entries(templates)) $('template').add(new Option(label, item.url))
$('template').onchange = () => {
  const url = $('template').value
  form.elements.baseURL.value = url
  form.elements.apiKey.value = ''
  const matched = Object.values(templates).find(t => t.url === url)
  if (matched) {
    if ('asrModel' in matched) form.elements.asrModel.value = matched.asrModel
    if ('vlModel' in matched) form.elements.vlModel.value = matched.vlModel
    if ('textModel' in matched) form.elements.textModel.value = matched.textModel
  }
}
$('fetchModels').onclick = () => loadModels(false)
on('settings', () => {
  form.reset()
  for (const [k, v] of Object.entries(config)) if (form.elements[k]) form.elements[k].value = v
  const urls = Object.values(templates).map(t => t.url)
  $('template').value = urls.includes(config.baseURL) ? config.baseURL : ''
  form.elements.apiKey.placeholder = config.hasKey ? '已保存 · 同地址留空保留' : '无鉴权服务可留空'
  form.elements.asrApiKey.placeholder = config.hasAsrKey ? '已保存 · 留空保留' : '留空则复用主密钥'
  form.elements.vlApiKey.placeholder = config.hasVlKey ? '已保存 · 留空保留' : '留空则复用主密钥'
  $('warning').textContent = ''
  $('dialog').showModal()
  if (config.baseURL && config.hasKey) loadModels(true)
})
$('cancel').onclick = () => $('dialog').close()
$('dialog').onclose = () => form.reset()
form.onsubmit = async event => {
  event.preventDefault()
  try {
    config = (await api('settings', Object.fromEntries(new FormData(form)))).settings
    $('dialog').close()
    notify('已保存至本机')
  } catch (err) { $('warning').textContent = err.message }
}

const md = markdownit({html: false}).disable(['image', 'link', 'autolink'])
// Parse TeX before Markdown consumes backslashes or underscores. Leave code spans intact.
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
md.renderer.rules.math = (tokens, i) => katex.renderToString(tokens[i].content,
  {displayMode: tokens[i].meta, throwOnError: false, trust: false, maxSize: 20, maxExpand: 500})

function add(parent, tag, text) {
  const el = document.createElement(tag)
  el.textContent = text
  parent.append(el)
  return el
}
function duration(t) {
  return [Math.floor(t / 60), Math.floor(t % 60)].map(v => String(v).padStart(2, '0')).join(':')
}
let importing = false
function controls() {
  const busy = recording || generating || importing || autoGenerating
  $('local').disabled = $('link').disabled = busy
  $('mark').disabled = !recording || pending.has('mark')
  $('pick').disabled = $('windowPick').disabled = $('refreshWin').disabled = recording || pending.has('pick') || pending.has('record')
  $('record').disabled = importing || pending.has('record') || pending.has('pick') || (!recording && !region)
  $('browserStart').disabled = importing || autoGenerating || pending.has('browserStart') || (!recording && !$('browserTab').value)
  $('browserStart').textContent = recording ? '停止挂课' : '2. 一键后台挂课'
  $('browserStart').classList.toggle('live', recording)
  $('browserSpeed').disabled = $('browserAutoGen').disabled = $('browserTab').disabled = recording || importing
  $('course').disabled = $('preset').disabled = recording || importing
  $('generate').disabled = busy
  $('generate').textContent = (generating || autoGenerating) ? '正在生成…' : current?.note ? '重新生成' : '生成笔记'
}
function status(s) {
  recording = s.recording
  globalF9 = s.globalF9
  autoGenerating = Boolean(s.autoGenerating)
  let stateText = s.importing || (autoGenerating ? '播完自动生成笔记中…' : recording ? (s.mode === 'browser' ? '后台挂课中 · ' : '录制中 · ') + s.session.course : '准备录制')
  $('state').textContent = stateText
  let meter = ''
  if (recording) {
    meter = '音量 ' + Math.round(s.volume * 100) + '% · 板书 ' + s.boardCount + ' · 打点 ' + s.session.bookmarks.length
    if (s.mode === 'browser' && s.videoDuration > 0) {
      meter = `播放 ${duration(s.videoTime)} / ${duration(s.videoDuration)} · ` + meter
    } else if (!globalF9) {
      meter += ' · F9 仅本页'
    }
  }
  $('meter').textContent = meter
  $('clock').textContent = duration(s.elapsed)
  $('record').classList.toggle('live', recording)
  $('record').textContent = recording ? '停止录制' : '开始录制'
  if (s.autoError) notify(s.autoError)
  else if (s.error && !importing && !current) notify(s.error)
  if ((wasRecording && !recording) || (wasAutoGenerating && !autoGenerating)) {
    list().then(() => { if (s.session) show(s.session).catch(() => {}) }).catch(() => {})
  }
  wasRecording = recording
  wasAutoGenerating = autoGenerating
  controls()
}
async function poll() {
  try {
    status(await api('status'))
    pollTick++
    if (browserOpened && !recording && pollTick % 2 === 0) {
      const res = await api('browser-tabs')
      browserOpened = Boolean(res.running)
      if (res.running) renderTabs(res.tabs || [], true)
    }
  } catch { notify('本地服务已断开，请检查启动窗口') }
  setTimeout(poll, 1000)
}
async function refreshWindows() {
  const {windows} = await api('windows')
  const sel = $('windowPick')
  sel.replaceChildren()
  windowMap.clear()
  sel.add(new Option(windows.length ? '选择录制窗口…' : '未检测到可选窗口', ''))
  for (const w of windows) {
    const key = String(w.hwnd)
    windowMap.set(key, w)
    sel.add(new Option(`${w.title} (${w.rect[2]}×${w.rect[3]})`, key))
  }
}
$('windowPick').onchange = () => {
  const w = windowMap.get($('windowPick').value)
  if (!w) return
  region = w.rect
  $('pick').textContent = `${w.rect[2]} × ${w.rect[3]} · 重选`
  if (!userEditedCourse) $('course').value = w.title.slice(0, 60)
  controls()
}
on('refreshWin', refreshWindows)

function renderTabs(tabs) {
  const sel = $('browserTab')
  const prev = sel.value
  sel.replaceChildren()
  tabMap.clear()
  sel.add(new Option(tabs.length ? '已自动同步课程标签页…' : '等待在课程浏览器中打开页面…', ''))
  let preferred = ''
  for (const t of tabs) {
    tabMap.set(t.wsUrl, t)
    sel.add(new Option(t.title, t.wsUrl))
    if (/ylb\.cpu\.edu\.cn|TeachingCenter/i.test(t.url)) preferred = t.wsUrl
  }
  if (preferred) sel.value = preferred
  else if (prev && tabMap.has(prev)) sel.value = prev
  else if (tabs.length) sel.value = tabs[tabs.length - 1].wsUrl
  const chosen = tabMap.get(sel.value)
  if (chosen && !userEditedCourse) {
    const cleanTitle = chosen.title.replace(/[-–—|].*?(统一身份认证|登录|课堂实录).*$/i, '').trim() || chosen.title
    if (cleanTitle && !/统一身份认证|登录|about:blank/i.test(cleanTitle)) {
      $('course').value = cleanTitle.slice(0, 60)
    }
  }
  controls()
}
$('browserTab').onchange = () => {
  const t = tabMap.get($('browserTab').value)
  if (t && !userEditedCourse) $('course').value = t.title.slice(0, 60)
  controls()
}
on('browserOpen', async () => {
  const url = $('browserUrl').value.trim() || 'https://id.cpu.edu.cn/sso/login'
  const res = await api('browser-open', {url})
  browserOpened = true
  renderTabs(res.tabs || [])
  notify('已打开统一认证登录页：登录完成后点击「直达课堂实录」选课即可')
})
on('browserCourse', async () => {
  const res = await api('browser-open', {url: COURSE_PORTAL_URL})
  browserOpened = true
  renderTabs(res.tabs || [])
  notify('已打开课堂实录：点开任意课程后，回来直接点「2. 一键后台挂课」即可')
})
on('browserStart', async () => {
  if (recording) {
    const s = await api('stop')
    status(s)
    await list()
    if (s.session) await show(s.session)
    return
  }
  const wsUrl = $('browserTab').value
  if (!wsUrl) throw Error('请先点击「1. 统一认证登录」或「直达课堂实录」并点开课程')
  const tab = tabMap.get(wsUrl)
  const course = $('course').value.trim() || (tab ? tab.title.slice(0, 60) : '课堂实录')
  $('course').value = course
  const speed = Number($('browserSpeed').value)
  const autoGenerate = $('browserAutoGen').checked
  const s = await api('browser-start', {course, preset: $('preset').value, wsUrl, speed, autoGenerate})
  status(s)
  notify('后台挂课已启动：直接切去干别的（不要点最小化），播完将自动停止并生成笔记')
})

async function importVideo(file) {
  const meta = {course: $('course').value.trim(), preset: $('preset').value}
  if (!meta.course) return notify('请先填写课程名称')
  importing = true
  controls()
  notify('正在导入，请保持控制台开启…')
  try {
    let result
    if (file) {
      if (!file.size || file.size > 8 * 1024 ** 3) throw Error('MP4 需为非空且不超过 8 GiB')
      const response = await fetch('/api/file', {method:'POST', body:file,
        headers:{'X-Lecture':'1','X-Video':encodeURIComponent(JSON.stringify(meta))}})
      result = await response.json()
      if (!response.ok) throw Error(result.error || '导入失败')
    } else {
      const url = $('url').value.trim()
      $('url').value = ''
      result = await api('link', {...meta, url})
    }
    await list()
    await show(result)
    notify('导入完成 · ' + duration(result.duration) + ' · 板书 ' + result.boardCount + ' 张')
  } catch (err) { notify(err) }
  finally { importing = false; controls() }
}
$('local').onclick = () => $('course').value.trim() ? $('file').click() : notify('请先填写课程名称')
$('file').onchange = () => {
  const file = $('file').files[0]
  if (file) importVideo(file)
  $('file').value = ''
}
$('link').onclick = () => importVideo()
on('pick', async () => {
  const box = await api('select')
  if (!box) return
  if (Math.min(...box.slice(2)) < 32) throw Error('选区过小，请重新框选')
  region = box
  $('windowPick').value = ''
  $('pick').textContent = box[2] + ' × ' + box[3] + ' · 重选'
})
on('record', async () => {
  const s = recording ? await api('stop') :
    await api('start', {course: $('course').value, preset: $('preset').value, region})
  status(s)
  await list()
  if (!s.recording && s.session) await show(s.session)
})
on('mark', async () => status(await api('bookmark')))
document.addEventListener('keydown', e => {
  if (e.key === 'F9' && recording && !globalF9 && !e.repeat) {
    e.preventDefault()
    $('mark').click()
  }
})
function ref(s) { return {course: s.course, sessionId: s.sessionId} }
async function list() {
  const items = await api('courses')
  const nav = $('list')
  nav.replaceChildren()
  const groups = new Map()
  if (!items.length) add(nav, 'small', '暂无录制')
  for (const s of items) {
    if (!groups.has(s.course)) {
      add(nav, 'h4', s.course)
      groups.set(s.course, add(nav, 'div', ''))
    }
    const button = add(groups.get(s.course), 'button', s.createdAt.slice(0,16).replace('T',' ') +
      '\n' + presets[s.preset] + ' · ' + duration(s.duration))
    button.dataset.id = s.sessionId
    button.onclick = () => show(s).catch(notify)
  }
  highlight()
}
function highlight() {
  for (const b of $('list').querySelectorAll('button')) b.classList.toggle('selected', b.dataset.id === current?.sessionId)
}
async function show(item) {
  const s = current = await api('detail', ref(item))
  highlight()
  $('title').textContent = s.course
  $('generate').hidden = false
  $('download').hidden = !s.note
  controls()
  const article = $('note')
  article.replaceChildren()
  add(article, 'small', s.createdAt.slice(0,16).replace('T',' ') + ' · ' + presets[s.preset] +
    ' · ' + duration(s.duration) + ' · 打点 ' + (s.bookmarks.map(duration).join('、') || '无'))
  if (!s.note) return add(article, 'p', '停止录制并配置 API 后，点击生成笔记。')
  add(article, 'div', '').innerHTML = md.render(s.note.report)
  for (const [label, lines] of [['板书', s.note.board], ['转写', s.note.transcript]]) {
    const details = add(article, 'details', '')
    add(details, 'summary', label)
    add(details, 'pre', lines.join('\n\n'))
  }
}
on('refresh', list)
on('generate', async () => {
  const target = ref(current)
  if (!confirm('将《' + target.course + '》的系统音频、板书、打点及文字发送至\n' +
    config.baseURL + '\n可能产生费用，已有笔记将在成功后覆盖。确认继续？')) return
  generating = true
  controls()
  try {
    await api('generate', {...target, baseURL: config.baseURL})
    if (current.sessionId === target.sessionId) await show(target)
  } finally { generating = false }
})
on('download', async () => {
  const title = $('title').innerHTML
  const body = $('note').outerHTML
  const css = await Promise.all(['/style.css', '/math.css'].map(async url => {
    const response = await fetch(url)
    if (!response.ok) throw Error('无法读取本地样式')
    return response.text()
  }))
  const html = '<!doctype html><html lang="zh-CN"><meta charset="utf-8">' +
    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; font-src data:">' +
    '<meta name="viewport" content="width=device-width,initial-scale=1"><title>' + title +
    '</title><style>' + css.join('\n') + '</style><main><h1>' + title + '</h1>' + body + '</main></html>'
  const a = document.createElement('a')
  a.href = URL.createObjectURL(new Blob([html], {type: 'text/html'}))
  a.download = 'lecture.html'
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 30000)
})
async function init() {
  const data = await api('init')
  config = data.settings
  presets = data.presets
  $('browserUrl').value = config.browserUrl || 'https://id.cpu.edu.cn/sso/login'
  for (const [id, label] of Object.entries(presets)) $('preset').add(new Option(label, id))
  refreshWindows().catch(() => {})
  poll()
  await list()
}
init().catch(notify)
