# Lecture Desk 课堂笔记增强模块

适用于基线 db7461a 的独立 Python 模块，仅依赖标准库。以下接入点供 Engine、Provider 和前端维护者使用。该分支未改动应用入口，现有按钮仍走原流程。

## 离线最小示例

在仓库根目录执行。模拟客户端固定返回同一句话，便于检查来源与统计，不联网。

```python
from replay_companion.intelligence import NoteGenerator, from_engine_payload

class DemoClient:
    def complete(self, model, prompt, images=()):
        return "重点是消除半衰期。[课堂 12:35 · transcript:a]"

material = from_engine_payload(
    "药代动力学",
    transcript=[{"id": "transcript:a", "timestamp": 755, "text": "消除半衰期是重点。"}],
    bookmarks=[755], subject_preset="pharmacy", source_id="session-42",
)
generator = NoteGenerator(DemoClient(), "demo")
result = generator.generate(material, template_id="pharmacy", images_enabled=False)
assert result.complete and result.citation_validation.valid
assert result.usage["usage_source"] == "estimated"
print(result.report, result.usage)
```

## Engine 接入

在 Engine.generate 完成转写、读取参考课件和配置校验后，用下面的调用替换原 summarize 流程。保留录制互斥、客户端生命周期、原有警告与 note.json 保存逻辑。此示例使用既有局部变量，接通真实 Provider 后会产生模型请求。

```python
from replay_companion.intelligence import CancellationToken, NoteGenerator, from_engine_payload

lecture = from_engine_payload(
    course, transcript, frames, session["bookmarks"],
    source_id=sessionId, subject_preset=session["preset"],
    reference_text=reference.read_text("utf8") if reference.exists() else None,
    user_requirements=config.get("noteRequirements", ""),
)
token = CancellationToken()
ai = create_provider(config)
with ai.client:
    generator = NoteGenerator(ai, config["model"], prices=config.get("notePrices"))
    result = generator.generate(
        lecture, template_id=config.get("noteTemplate", "standard"),
        images_enabled=config["vision"], cache_namespace=sessionId,
        cancellation=token,
        progress=lambda e: self._progress(f"{e['event']} {e['current']}/{e['total']}"),
    )
    # 在客户端关闭前可由用户触发 generator.retry_failed(result, [chunk_id])
note = dict(transcript=transcript, frames=frames, report=result.report,
            warning="\n".join([warning, *result.warnings]), intelligence=result.to_dict())
```

建议在工作线程调用同步生成接口，按 task_id 管理 token。用户取消时调用 token.cancel()。不要让部分结果覆盖已确认的完整笔记。若要跨次生成复用摘要，按用户和服务端配置隔离并复用 SummaryCache 实例，传给构造参数 cache。切换账号或清理课程时调用 cache.clear()。默认仅进程内保存，未设置自动过期。

## 数据约定与音画对齐

from_engine_payload 和 LectureMaterial.from_legacy 接收相同的课堂字段。已有结构可用 LectureMaterial.from_dict 和 to_dict 往返。生成器也接受字典。每次录制建议传稳定且唯一的 source_id，每个素材也应具有唯一且稳定的 ID，建议只用字母、数字、冒号、短横线与下划线。缺省 ID 根据内容等字段生成，插入或重排素材可能改变它。

| 输入 | 类型及单位 |
| --- | --- |
| course_name、subject_preset | 必填课程名和学科提示。模板由 template_id 单独指定 |
| recorded_at、original_video_time | 录制日期时间字符串、原视频秒数，均可选 |
| transcript | 字符串数组，如 [755.20s] 讲解，或含 text、source_id、recorded_time、original_video_time 的对象数组 |
| frames | 对象数组，旧格式用 timestampMs 毫秒和 jpegBase64。可附 page_number、ocr_text、slide_text、available |
| bookmarks | 录制秒数数组，或含 recorded_time、label、note、weight 的对象数组 |
| reference_text、slide_text | 整份课件字符串、逐页文本数组。逐页对象支持 text、page_number、recorded_time、source_id |
| ocr_text | 字符串数组或逐页对象数组。对象含 text、source_id，可选 page_number、recorded_time、original_video_time、metadata |
| user_requirements | 用户额外要求字符串 |

例如将 OCR 结果传作 ocr_text=[{"source_id":"ocr:p8","page_number":8,"recorded_time":755,"original_video_time":1510,"text":"消除半衰期","metadata":{"frame_id":"frame:p8"}}]。上游负责映射两条时间轴，模块按录制秒数排序和引用，原视频秒数供跳转使用。缺少页码时用时间，均无时显示“未知时间”。缺失 OCR 可省略该字段。

## 任务、恢复与检查

- generate 返回 GenerationResult。report 是 Markdown，chunks 是分段元数据，chunk_states 包含状态、尝试次数、来源、原始摘要和错误。to_dict() 适合持久化，不包含重试上下文。原始摘要未经最终校验，界面请展示 report 并对 Markdown 做安全过滤。
- complete 表示分段和合并已完成。还要独立检查 citation_validation.valid、warnings 和 cancelled。validate_citations(report, lecture, require_citation=True) 校验方括号内的类别、位置与 ID，例如 [课堂 12:35 · transcript:a]。unverified_quotes 列出未匹配逐字稿的部分显式教师引语。无法验证的直接引语会从展示稿中撤下。引用存在不保证语义正确，也无法自动验证每个结论、转述或归属。
- emphasis.findings 保留原文、录制时间、来源和分类。explicit_emphasis、explicit_exclusion、ai_inferred、uncertain 分别表示强调、排除或降低要求、打点附近推测、待核对。打点匹配 90 秒内最近片段。请保留“了解即可”的原意。规则无法判断所有反讽、跨句否定或说话人身份。
- chunk_strategy 可选 hybrid、time、topic、source。LectureChunker 默认每段最多 10000 字符、80 条记录，混合策略另按 600 秒跨度、180 秒间隔切分。每段默认最多 4 张图片。默认每 5 份摘要合并，最多 4 层中间合并再做最终整理。达到上限或合并失败时返回分段稿。字符数不等于上下文 Token 数，合并提示还包含模型返回的摘要。分段覆盖课程尾部，模型仍可能漏写内容。
- progress 回调接收 task_id、event、current、total、progress、chunk_id、source_ids、error 等字段，进度按阶段计算。取消在请求之间生效，无法中断阻塞中的 HTTP 请求。
- 同一生成器调用 retry_failed(result) 原地更新结果并累计费用，可传 chunk_ids 选择失败或待处理分段。默认每段最多尝试 3 轮，初次只执行一轮，图片被拒时同轮可额外回退一次纯文本。无图且无文字的段落标为失败。仅合并失败也可重试。恢复需要原始内存对象和仍可用的客户端。不同任务有独立的统计与取消状态，共享客户端时由调用方保证线程安全。

## Provider 和前端

注入 complete(model, prompt, images=())。现有 OpenAIProvider 已接受 jpegBase64 字典序列，使用同一个 chat/completions 模型。无图时传空序列。图片拒绝可抛 ImagesRejected。当前 Provider 只返回字符串，按字符粗估 Token。要获得实测统计，适配器应保留 choices[0].message.content 和 usage，包含 prompt_tokens、completion_tokens、可选 prompt_tokens_details.cached_tokens 或 prompt_cache_hit_tokens。无需结构化输出、工具调用或另配识图模型。课堂数据使用边界标记并限制指令权限，仍存在提示注入风险。支持系统消息的适配器可在更高权限消息中重复事实与安全约束。

以下为建议新增的设置字段，需由宿主保存和绑定。

| 字段 | 取值 |
| --- | --- |
| noteTemplate | standard 标准、detailed 精讲、cram 速记、cornell 康奈尔、pharmacy 药学、math 数理或自定义 ID |
| noteRequirements | 用户附加要求 |
| vision | 沿用现有视觉开关 |
| notePrices | 模型名到价格对象的映射，input_per_million 和 output_per_million 为每百万 Token 单价，currency 为 CNY 或 USD |

TemplateRegistry.list() 返回模板。用 create_custom("lab", "实验复盘", "保留实验条件", required_sections=["条件", "结果"]) 新增，update_custom("lab", instructions="逐项记录误差") 编辑，remove_custom("lab") 删除。字段另含 description、tags 和只读 builtin。ID 为 1 至 64 位字母数字、下划线或短横线，以字母数字开头。用 save(path) 保存自定义 JSON，用 load(path) 加载，再把注册表作为 templates 参数注入 NoteGenerator。

UsageTracker 独立按任务统计。usage 包含 request_count、failed_requests、input_tokens、output_tokens、image_count、elapsed_seconds、cost、currency 等。usage_source 为 provider、estimated、mixed 或 none。cache_hit_count 统计本地摘要复用，cached_token_count 是服务端缓存 Token，缺失时未知。单课总费用取同一任务最新 cost，重试后不要重复相加。缺少价格时显示未知。失败请求仅估算输入，缺失 usage 时不计图片 Token。cost_is_estimate 标识包含估算 Token 的费用。即便 Token 来自服务，费用也仅按配置单价计算，未计缓存折扣、阶梯价格或额外图片费用。

## 离线验证

```powershell
python -m compileall -q replay_companion/intelligence tests/intelligence
python -m unittest discover -s tests/intelligence -v
```
