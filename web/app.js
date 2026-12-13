'use strict'
const $ = id => document.getElementById(id)
const form = $('config')
const templates = {
  'OpenAI 兼容中转站（自填）': '',
  'OpenAI · GPT': 'https://api.openai.com/v1',
  'DeepSeek': 'https://api.deepseek.com/v1',
  '阿里百炼 · 北京': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
  '硅基流动': 'https://api.siliconflow.cn/v1',
  '智谱 GLM': 'https://open.bigmodel.cn/api/paas/v4',
  'Gemini · OpenAI 兼容': 'https://generativelanguage.googleapis.com/v1beta/openai'
}
let config, presets, region, current, recording = false, globalF9 = false, generating = false, autoGenerating = false
let windowMap = new Map(), tabMap = new Map(), wasRecording = false, wasAutoGenerating = false
let selectedTab = null, lastError = null, pollTick = 0, userEditedCourse = false
let notificationCursor = 0, recoverySignature = ''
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
    controls()
    $(id).disabled = true
    try { await fn() } catch (err) { notify(err) }
    finally { pending.delete(id); $(id).disabled = false; controls() }
  }
}

$('course').addEventListener('input', () => { userEditedCourse = Boolean($('course').value.trim()) })

function destination() {
  const {baseURL, model, vision} = config
  return {baseURL, model, vision}
}
function privacy() {
  if (!config.hasKey && config.baseURL === templates['阿里百炼 · 北京'] && $('browserAutoGen').checked) {
    $('privacy').textContent = '尚未配置 API Key。播完将保留本地逐字稿，生成复习笔记前请先完成 API 设置。'
    return
  }
  const material = config.vision ? '逐字稿、打点和 PPT 关键帧' : '逐字稿和打点'
  $('privacy').textContent = $('browserAutoGen').checked
    ? '播完将把' + material + '发送至 ' + config.baseURL + '（' + config.model + '），可能产生费用。音频始终留在本机。'
    : '播完自动停录，素材仅保存在本机。'
}
$('browserAutoGen').onchange = privacy
for (const [label, url] of Object.entries(templates)) $('template').add(new Option(label, url))
const fields = form.elements
function resetEndpoint() {
  fields.apiKey.value = fields.model.value = ''
  fields.vision.checked = fields.clearKey.checked = false
  fields.apiKey.placeholder = config.hasKey && fields.baseURL.value === config.baseURL ? '已保存 · 同地址留空保留' : '无鉴权服务可留空'
  $('models').replaceChildren()
  $('warning').textContent = ''
}
$('template').onchange = () => {
  fields.baseURL.value = $('template').value
  resetEndpoint()
}
fields.baseURL.oninput = () => {
  $('template').value = Object.values(templates).includes(fields.baseURL.value) ? fields.baseURL.value : ''
  resetEndpoint()
}
$('fetchModels').onclick = async () => {
  const baseURL = fields.baseURL.value.trim()
  const apiKey = fields.apiKey.value.trim()
  $('fetchModels').disabled = true
  $('warning').textContent = '正在拉取模型列表…'
  try {
    const {models} = await api('models', {baseURL, apiKey, clearKey: fields.clearKey.checked})
    if (baseURL !== fields.baseURL.value.trim() || apiKey !== fields.apiKey.value.trim()) return
    $('models').replaceChildren(...models.map(name => new Option(name, name)))
    $('warning').textContent = models.length ? '已拉取 ' + models.length + ' 个模型，点击模型名称选择' : '列表为空，请手动填写模型名称'
    fields.model.focus()
    fields.model.select()
  } catch (err) { $('warning').textContent = err.message }
  finally { $('fetchModels').disabled = false }
}
on('settings', () => {
  form.reset()
  fields.baseURL.value = config.baseURL
  $('template').value = Object.values(templates).includes(config.baseURL) ? config.baseURL : ''
  resetEndpoint()
  fields.model.value = config.model
  fields.vision.checked = config.vision
  $('dialog').showModal()
})
$('cancel').onclick = () => $('dialog').close()
$('dialog').onclose = () => form.reset()
form.onsubmit = async event => {
  event.preventDefault()
  try {
    config = (await api('settings', {...Object.fromEntries(new FormData(form)), vision: fields.vision.checked})).settings
    privacy()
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
function sizeText(bytes) {
  if (bytes >= 1024 ** 3) return (bytes / 1024 ** 3).toFixed(1) + ' GB'
  if (bytes >= 1024 ** 2) return (bytes / 1024 ** 2).toFixed(0) + ' MB'
  return (bytes / 1024).toFixed(0) + ' KB'
}
function renderStorage(storage) {
  if (!storage) return
  const categories = storage.categories || {}
  const free = storage.state === 'unknown' || storage.freeBytes == null ? '未知' : sizeText(storage.freeBytes)
  const estimate = storage.estimatedSeconds == null ? '' : ' · 按当前写入速率约 ' + duration(storage.estimatedSeconds)
  const warning = storage.state === 'low' ? '空间偏低 · ' : storage.state === 'critical' ? '空间不足 · ' : ''
  $('storageInfo').textContent = `${warning}剩余 ${free} · 音频 ${sizeText(categories.audio || 0)} · 截图 ${sizeText(categories.screenshots || 0)} · 模型 ${sizeText(categories.models || 0)} · 临时 ${sizeText(categories.temporary || 0)}${estimate}`
  $('storageInfo').classList.toggle('warning', storage.state === 'low' || storage.state === 'critical')
}
function renderRecoveries(items = []) {
  const signature = JSON.stringify(items)
  if (signature === recoverySignature) return
  recoverySignature = signature
  const section = $('recoveries'), container = $('recoveryList')
  section.hidden = !items.length
  container.replaceChildren()
  for (const item of items) {
    const row = document.createElement('div')
    row.className = 'recovery-item'
    const title = add(row, 'p', `${item.course || '未命名课程'} · ${duration(item.duration || 0)} · ${item.source === 'browser' ? '云课堂' : '窗口录制'}`)
    title.className = 'recovery-title'
    const actions = document.createElement('div')
    actions.className = 'row'
    const resume = add(actions, 'button', '继续录制')
    resume.onclick = async () => {
      try {
        if (item.source === 'browser') {
          const tabId = $('browserTab').value
          if (!tabId) throw Error('请先在专用浏览器打开对应课程页，再选择课程标签页')
          if (!confirm(`确认所选页面对应《${item.course}》？将尝试定位到保存进度（约 ${duration(item.playbackTime || 0)}）后继续录制。续录结束后请手动生成笔记。`)) return
          status(await api('recovery-continue', {sessionId:item.sessionId, tabId}))
        } else {
          if (!region) throw Error('请先重新选择对应课程窗口或框选录制区域')
          if (!confirm(`请确认已选中《${item.course}》并手动调到上次中断处。继续录制？`)) return
          status(await api('recovery-continue-screen', {sessionId:item.sessionId, region}))
        }
        notify('已继续录制；新增素材将从已保存时间点继续编号。')
        await list()
      } catch (err) { notify(err) }
    }
    const notes = add(actions, 'button', '保留素材并生成笔记')
    notes.onclick = async () => {
      if (!confirmGeneration(item)) return
      generating = true
      controls()
      try {
        await api('recovery-notes', {sessionId:item.sessionId, ...destination()})
        await list()
        await show({course:item.course, sessionId:item.sessionId})
        notify('已保留原有素材并生成笔记。')
      } catch (err) { notify(err) }
      finally { generating = false; controls() }
    }
    const abandon = add(actions, 'button', '放弃恢复')
    abandon.onclick = async () => {
      if (!window.confirm('放弃恢复？这只会标记任务，不会删除录音、关键帧或笔记。')) return
      try {
        await api('recovery-abandon', {sessionId:item.sessionId})
        notify('已放弃恢复；原始素材仍保留。')
        recoverySignature = ''
        status(await api('status', {notificationCursor}))
      } catch (err) { notify(err) }
    }
    row.append(actions)
    container.append(row)
  }
}
function renderNotifications(events = []) {
  for (const event of events) {
    if (event.id <= notificationCursor) continue
    notificationCursor = Math.max(notificationCursor, event.id || 0)
    if (!event.native) notify(`${event.title}：${event.message}`)
  }
}
let importing = false
function controls() {
  const busy = recording || generating || importing || autoGenerating
  $('settings').disabled = $('browserOpen').disabled = busy || pending.has('browserOpen') || pending.has('browserStart')
  $('local').disabled = $('link').disabled = busy
  $('mark').disabled = !recording || pending.has('mark')
  $('pick').disabled = $('windowPick').disabled = $('refreshWin').disabled = recording || pending.has('pick') || pending.has('record')
  $('record').disabled = importing || generating || autoGenerating || pending.has('record') || pending.has('pick') || (!recording && !region)
  $('browserStart').disabled = importing || generating || autoGenerating || pending.has('browserStart') || (!recording && !$('browserTab').value)
  $('browserStart').textContent = recording ? '停止录制' : '2. 一键后台挂课'
  $('browserStart').classList.toggle('live', recording)
  $('browserSpeed').disabled = $('browserAutoGen').disabled = $('browserTab').disabled = recording || importing
  $('course').disabled = $('preset').disabled = recording || importing
  for (const button of $('recoveryList').querySelectorAll('button')) button.disabled = busy
  $('cachePreview').disabled = busy
  $('generate').disabled = busy
  $('generate').textContent = (generating || autoGenerating) ? '正在生成…' : current?.note ? '重新生成' : '生成笔记'
}
function status(s) {
  recording = s.recording
  globalF9 = s.globalF9
  autoGenerating = Boolean(s.autoGenerating)
  const stateText = s.importing || s.progress || (autoGenerating ? '播完自动生成笔记中…' : recording ? (s.mode === 'browser' ? '后台挂课中 · ' : '录制中 · ') + s.session.course : '准备录制')
  $('state').textContent = stateText
  let meter = ''
  if (recording) {
    meter = '音量 ' + Math.round(s.volume * 100) + '% · 板书 ' + s.boardCount + ' · 打点 ' + s.session.bookmarks.length
    if (s.mode === 'browser') {
      const rate = s.playbackRate == null ? '检测中' : '实际 ' + s.playbackRate + '×'
      const total = s.videoDuration ? ' / ' + duration(s.videoDuration) : ''
      meter = (s.paused ? '已暂停' : rate) + ' · 视频 ' + duration(s.videoTime) + total + ' · ' + meter
    } else if (!globalF9) {
      meter += ' · F9 仅本页'
    }
  }
  $('meter').textContent = meter
  $('clock').textContent = (recording ? '已录 ' : '') + duration(s.elapsed)
  $('record').classList.toggle('live', recording)
  $('record').textContent = recording ? '停止录制' : '开始录制'
  const alerts = (s.health?.alerts || []).map(item => item.message)
  $('progress').textContent = [...alerts, s.warning].filter(Boolean).join(' · ')
  renderStorage(s.storage)
  renderRecoveries(s.recoveries)
  $('notificationsEnabled').checked = s.notificationsEnabled !== false
  renderNotifications(s.notificationEvents)
  if (recording) $('portalStatus').hidden = true
  const error = s.autoError || s.error
  if (error && error !== lastError) notify(error)
  lastError = error
  if ((wasRecording && !recording) || (wasAutoGenerating && !autoGenerating)) {
    list().then(() => s.session && show(s.session)).catch(notify)
  }
  wasRecording = recording
  wasAutoGenerating = autoGenerating
  controls()
}
async function poll() {
  try {
    status(await api('status', {notificationCursor}))
    pollTick++
    if (!recording && !importing && !autoGenerating && !generating && pollTick % 2 === 1) {
      const res = await api('browser-tabs')
      renderTabs(res)
    }
  } catch (err) { notify(err instanceof TypeError ? '本地服务已断开，请检查启动窗口' : err) }
  setTimeout(poll, 1000)
}
async function previewCache() {
  const preview = await api('storage-preview')
  const panel = $('cachePanel')
  panel.replaceChildren()
  panel.hidden = false
  if (!preview.files.length) {
    panel.textContent = '没有可清理的模型或临时缓存；录音、笔记和未完成任务不在清理范围内。'
    return
  }
  const summary = add(panel, 'p', `可清理 ${preview.files.length} 个模型/临时文件，共 ${sizeText(preview.totalBytes)}。原始录音、课程笔记和未完成任务数据不会删除。`)
  const list = document.createElement('ul')
  for (const file of preview.files) add(list, 'li', `${file.name} · ${sizeText(file.sizeBytes)}`)
  panel.append(list)
  const clear = add(panel, 'button', '确认清理这些缓存')
  clear.onclick = async () => {
    if (!window.confirm(`确认清理 ${preview.files.length} 个缓存文件，共 ${sizeText(preview.totalBytes)}？`)) return
    try {
      const result = await api('storage-clear', {token:preview.token})
      panel.textContent = `已清理 ${result.filesRemoved} 个文件，释放 ${sizeText(result.bytesFreed)}。`
      status(await api('status', {notificationCursor}))
    } catch (err) { notify(err) }
  }
}
$('cachePreview').onclick = () => previewCache().catch(notify)
$('notificationsEnabled').onchange = async () => {
  const enabled = $('notificationsEnabled').checked
  try { await api('notifications', {enabled}) }
  catch (err) { $('notificationsEnabled').checked = !enabled; notify(err) }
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
  if (!userEditedCourse) $('course').value = w.title.replace(/[\\/]/g, ' · ').slice(0, 60)
  controls()
}
on('refreshWin', refreshWindows)

function syncTitle() {
  const tab = tabMap.get($('browserTab').value)
  if (tab && !userEditedCourse) $('course').value = tab.title.replace(/[\\/]/g, ' · ').slice(0, 80)
}
function renderTabs({tabs, portal}) {
  const hint = $('portalStatus')
  const messages = {
    loading: '正在登录云课堂。若回调页停留超过 60 秒，将在原标签页尝试打开学生首页一次。',
    recovering: '正在原窗口重新打开学生首页，请等待学校完成跳转。',
    stalled: '已尝试恢复一次。若仍卡住，请关闭卡住的标签页，再点「1. 打开云课堂」。',
    home: '请在云课堂首页点击「课堂实录」，打开要播放的课程。',
    library: '已进入课堂实录列表，请选好周次和节次，打开视频后再挂课。'
  }
  hint.hidden = !portal || tabs.some(tab => tab.rank >= 2)
  hint.textContent = messages[portal] || ''

  const sel = $('browserTab')
  tabMap = new Map(tabs.map(t => [t.id, t]))
  if (!tabMap.has(selectedTab)) selectedTab = null
  if (document.activeElement !== sel || !tabMap.has(sel.value)) {
    sel.replaceChildren(new Option('等待在专用浏览器中打开录播…', ''))
    for (const t of tabs) sel.add(new Option(t.title, t.id))
    sel.value = selectedTab || tabs[0]?.id || ''
  }
  if (!$('windowPick').value) syncTitle()
  controls()
}
$('browserTab').onchange = () => {
  selectedTab = $('browserTab').value
  syncTitle()
  controls()
}
on('browserOpen', async () => {
  const res = await api('browser-open')
  selectedTab = null
  renderTabs(res)
})
on('browserStart', async () => {
  if (recording) {
    const s = await api('stop')
    status(s)
    await list()
    if (s.session) await show(s.session)
    return
  }
  const tabId = $('browserTab').value
  if (!tabId) throw Error('请先打开云课堂并点开录播课')
  const tab = tabMap.get(tabId)
  const course = $('course').value.trim() || (tab ? tab.title.slice(0, 60) : '课堂实录')
  $('course').value = course
  const speed = Number($('browserSpeed').value)
  const autoGenerate = $('browserAutoGen').checked
  const s = await api('browser-start', {course, preset: $('preset').value, tabId, speed, autoGenerate, ...destination()})
  status(s)
  notify('后台挂课已启动，请不要最小化窗口，直接切去干别的即可。')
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
  if (!s.note && !s.transcript) return add(article, 'p', '停止录制并配置 API 后，点击生成笔记。')
  if (!s.note) {
    add(article, 'p', '本地逐字稿已保存，配置对话模型后可继续生成笔记。')
    add(article, 'pre', s.transcript.join('\n\n'))
    return
  }
  if (s.note.warning) add(article, 'p', s.note.warning).className = 'warning'
  add(article, 'div', '').innerHTML = md.render(s.note.report)
  if (s.note.board?.length) add(article, 'pre', s.note.board.join('\n\n'))
  add(article, 'h3', '课堂时间轴 · 录制时间')
  const timeline = (s.note.transcript || []).map(text => ({
    timestampMs: Number(text.match(/^\[([\d.]+)s\]/)?.[1] || 0) * 1000, text
  }))
  timeline.push(...(s.note.frames || []))
  for (const item of timeline.sort((a, b) => a.timestampMs - b.timestampMs)) {
    if (item.text) add(article, 'p', item.text)
    else {
      const figure = add(article, 'figure', '')
      const image = add(figure, 'img', '')
      image.alt = 'PPT · ' + duration(item.timestampMs / 1000)
      image.src = 'data:image/jpeg;base64,' + item.jpegBase64
      add(figure, 'figcaption', image.alt)
    }
  }
}
on('refresh', list)
function confirmGeneration(target) {
  return confirm('将《' + target.course + '》的逐字稿、打点及课件文字' + (config.vision ? '和 PPT 关键帧' : '') + '发送至\n' +
    config.baseURL + '\n可能产生费用，已有笔记将在成功后覆盖。确认继续？')
}
on('generate', async () => {
  const target = ref(current)
  if (!confirmGeneration(target)) return
  generating = true
  controls()
  try {
    await api('generate', {...target, ...destination()})
  } finally {
    generating = false
    if (current.sessionId === target.sessionId) await show(target)
  }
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
    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; font-src data:; img-src data:">' +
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
  privacy()
  for (const [id, label] of Object.entries(presets)) $('preset').add(new Option(label, id))
  refreshWindows().catch(() => {})
  poll()
  await list()
}
init().catch(notify)
