'use strict'
const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')

class Element {
  value = ''
  children = []
  dataset = {}
  replaceChildren() { this.children = [] }
  append(item) { this.children.push(item) }
  setAttribute(key, value) { this[key] = value }
  addEventListener(name, callback) { this[name] = callback }
}
const nodes = {}
const get = id => nodes[id] ||= new Element()
const ctx = {
  document: { getElementById: get, createElement: () => new Element() },
  window: { markdownit: () => ({
    disable() { return this }, inline: { ruler: { before() {} } }, renderer: { rules: {} },
  }) },
}
const app = fs.readFileSync('web/app.js', 'utf8')
vm.runInNewContext(app.replace(/\nboot\(\)\s*$/, ''), ctx)
get('modalMetadata').showModal = () => {}
get('metaCourse').focus = () => {}
get('metaCourse').select = () => {}
ctx.openMetadataModal({session_id: 'one', course: '药理学'})
assert.equal(get('metaCourse').value, '药理学')
get('metaCourse').value = '未保存的修改'
ctx.openMetadataModal({session_id: 'two', course: '高数'})
assert.equal(get('metaCourse').value, '高数')
assert.equal(get('metaCourse').defaultValue, '高数')
assert.equal(ctx.cleanCourseName('教学中心 - 药理学 - 课堂实录'), '药理学')
assert.equal(ctx.cleanCourseName('播放器 | 高数 - 在线学习'), '高数')
assert.equal(ctx.cleanCourseName('D:\\课\\2026-12-12_08-30-00_有机化学_1080p_merged.mp4', true), '有机化学')
assert.equal(ctx.cleanCourseName('20261212083000_1080p_merged.mp4', true), '')
assert.equal(ctx.cleanCourseName('乱码�'), '')
assert.doesNotMatch(ctx.cleanCourseName('高数:例题?*"<>|'), /[\\/:*?"<>|]/)
for (const [template, courses] of Object.entries({
  pharmacy: ['药理学', '药剂', '分子生物学', '生物化学', '临床医学', '药物分析', '无机化学'],
  math: ['数理统计', '物理化学', '离散数学', '高数', '微积分'],
  coding: ['C', 'C语言', 'C++', 'Python', '大数据', 'Java', '操作系统', '计算机网络'],
  cram: ['马原', '药事管理', '习概', '近代史', '经济学'],
  standard: ['大学英语', '音乐鉴赏', ''],
})) for (const name of courses) assert.equal(ctx.matchTemplate(name), template, name)
ctx.prefill('off', '高数')
assert.equal(get('offTemplate').value, 'math')
ctx.prefill('off', '药理学')
assert.equal(get('offTemplate').value, 'pharmacy')
get('offCourse').dataset.manual = '1'
ctx.prefill('off', 'Java')
assert.equal(get('offCourse').value, '药理学')
get('offCourse').value = ''
get('offTemplate').dataset.manual = '1'
ctx.prefill('off', 'Java')
assert.equal(get('offCourse').value, 'Java')
assert.equal(get('offTemplate').value, 'pharmacy')
assert.equal(ctx.withoutTimeCitations('定义 [课堂 10:06 · transcript:0080]。'), '定义。')
assert.equal(ctx.citationLabel('[PPT 第 3 页 · frame:003]'), 'PPT 第 3 页')
get('setModel').value = 'custom'
assert.equal(ctx.setModels(['A', 'Foo/Model', 'A', null]), 2)
assert.match(get('modelCount').textContent, /2/)
get('modelSearch').value = 'FOO'
ctx.renderModels()
const items = get('setModelList').children
assert.equal(items.length, 1)
items[0].click()
assert.equal(get('setModel').value, 'Foo/Model')
assert.equal(items[0]['aria-pressed'], 'true')
get('setModel').value = 'manual'
ctx.syncModelSelection()
assert.equal(items[0]['aria-pressed'], 'false')
ctx.setModels([])
assert.equal(get('modelPicker').hidden, true)
assert.equal(get('setModel').value, 'manual')

// Rendering must leave the underlying note and ordinary times intact.
const original = '结论 [课堂 10:06 · transcript:0080]、[课堂 20:10 · transcript:0153]。'
ctx.NodeFilter = {SHOW_TEXT: 4}
vm.runInNewContext('md.render = text => text', ctx)
for (const interactiveCitations of [true, false]) {
  const textNode = {data: original}
  ctx.document.createTreeWalker = () => ({
    currentNode: textNode, nextNode() { if (!this.seen) return (this.seen = true) },
  })
  const target = {}
  ctx.renderMarkdownSafe(target, original, {interactiveCitations})
  assert.equal(textNode.data, '结论。')
  assert.equal(target.innerHTML, original)
}
assert.equal(ctx.withoutTimeCitations('实验在 10:06 开始 [视频 01:10:06]。'), '实验在 10:06 开始。')
assert.equal(ctx.withoutTimeCitations('参见 [PPT 第 3 页 · frame:003]'), '参见 [PPT 第 3 页 · frame:003]')

// The two reader panels can be collapsed independently without rebuilding the note.
let layout
ctx.localStorage = {getItem: () => layout, setItem: (_, value) => { layout = value }}
ctx.window.matchMedia = () => ({matches: false, addEventListener() {}})
ctx.bindReaderLayout()
assert.equal(get('readerTocPanel').hidden, false)
assert.equal(get('readerInspector').hidden, true)
get('toggleReaderInspector').click()
get('toggleReaderToc').click()
assert.equal(get('readerTocPanel').hidden, true)
assert.equal(get('readerInspector').hidden, false)
get('toggleReaderInspector').click()
assert.equal(get('readerInspector').hidden, true)
assert.equal(get('toggleReaderFocus').textContent, '展开两侧')
ctx.bindReaderLayout()
assert.equal(get('toggleReaderToc')['aria-expanded'], 'false')
assert.equal(get('toggleReaderInspector')['aria-expanded'], 'false')
get('toggleReaderFocus').click()
assert.equal(get('readerTocPanel').hidden, false)
assert.equal(get('readerInspector').hidden, false)
get('toggleReaderInspector').click()
assert.equal(get('readerTocPanel').hidden, false)
assert.equal(get('readerInspector').hidden, true)
get('toggleReaderFocus').click()
assert.equal(get('readerTocPanel').hidden, true)
assert.equal(get('readerInspector').hidden, true)
ctx.document.querySelectorAll = () => []
ctx.activateInspectorTab('transcript')
assert.equal(get('readerInspector').hidden, false)
assert.equal(JSON.parse(layout).inspector, false)

// Respect a configured default and restore the prior preset after a keyword match.
vm.runInNewContext("state.config = {noteTemplate:'cornell'}; state.templates = [{id:'cornell',builtin:true},{id:'math',builtin:true,name:'数理推导'},{id:'my-notes',builtin:false}]", ctx)
get('dashPreset').value = 'biomed'
for (const title of ['', '大学英语']) {
  ctx.prefill('dash', title)
  assert.equal(get('dashTemplate').value, 'cornell')
  assert.equal(get('dashPreset').value, 'biomed')
  assert.equal(get('dashMatch').textContent, '')
}
ctx.prefill('dash', '高数')
assert.equal(get('dashTemplate').value, 'math')
assert.equal(get('dashPreset').value, 'math')
ctx.prefill('dash', '大学英语')
assert.equal(get('dashTemplate').value, 'cornell')
assert.equal(get('dashPreset').value, 'biomed')
vm.runInNewContext("state.config.noteTemplate = 'my-notes'", ctx)
for (const title of ['高数', '', '音乐', 'Python']) {
  ctx.prefill('dash', title)
  assert.equal(get('dashTemplate').value, 'my-notes')
  assert.equal(get('dashPreset').value, 'biomed')
  assert.equal(get('dashMatch').textContent, '')
}

const savedPrefs = new Map()
ctx.localStorage = {getItem: k => savedPrefs.get(k) ?? null, setItem: (k, v) => savedPrefs.set(k, v)}
const silentTask = {taskId: 'first', course: '高数', status: 'completed', mode: 'fast_text', result: {voiceWarning: '静音'}}
ctx.renderDashboardVoiceWarning(silentTask)
assert.equal(get('dashVoiceWarning').hidden, false)
ctx.dismissDashboardVoiceWarning()
ctx.renderDashboardVoiceWarning(silentTask)
assert.equal(get('dashVoiceWarning').hidden, true)
assert.deepEqual(JSON.parse(savedPrefs.get('ld_ignored_voice_tasks')), ['first'])
ctx.renderDashboardVoiceWarning({...silentTask, taskId: 'second'})
assert.equal(get('dashVoiceWarning').hidden, false)
ctx.renderDashboardVoiceWarning({taskId: 'third', status: 'running'})
assert.equal(get('dashVoiceWarning').hidden, true)
ctx.showVoiceWarning(get('readerVoiceWarning'), '静音', 'fast_text')
assert.equal(get('readerVoiceWarning').hidden, false)
assert.equal(get('readerVoiceWarning').children[1].textContent, '切换到完整图文模式')

let jumped = false
const block = {textContent: '向量的基 [课堂 02:15 · transcript:0010]', scrollIntoView() { jumped = true }}
const entries = ctx.noteTimelineEntries([
  {data: '复习 [视频 01:00:01]'},
  {data: block.textContent, parentElement: {closest: () => block}},
  {data: '重复 [课堂 02:15 · transcript:0010]'},
])
assert.deepEqual(Array.from(entries, item => item.seconds), [135, 3601])
assert.equal(entries[0].text, '向量的基')
assert.equal(ctx.noteTimelineEntries([{data: '课堂练习 [01:23]'}])[0].seconds, 83)
ctx.renderNoteTimeline(entries)
get('noteTimelineList').children[0].click()
assert.equal(jumped, true)
get('noteTimeline').open = false
get('noteTimeline').toggle()
assert.equal(savedPrefs.get('ld_note_timeline'), 'closed')
ctx.renderNoteTimeline([])
assert.equal(get('noteTimeline').hidden, true)

assert.equal(ctx.directSummary({}), null)
assert.equal(ctx.directSummary({remoteDeleted: null}), null)
assert.match(ctx.directSummary({remoteDeleted: true}).textContent, /已清理/)
assert.match(ctx.directSummary({remoteDeleted: false}).textContent, /删除未确认/)
assert.match(ctx.astraBackgroundNotice('https://api.openai.com/v1/'), /临时保存/)
assert.equal(ctx.astraBackgroundNotice('https://other.example/v1'), '')
