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
