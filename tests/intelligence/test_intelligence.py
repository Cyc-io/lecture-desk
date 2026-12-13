import re
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from replay_companion.intelligence import (
    CancellationToken,
    EmphasisExtractor,
    LectureChunker,
    LectureMaterial,
    ModelPrice,
    NoteGenerator,
    TemplateError,
    TemplateRegistry,
    UsageTracker,
    from_engine_payload,
    validate_citations,
)


class ImagesRejected(Exception):
    pass


def _answer_for_prompt(prompt):
    material = prompt.split("<MATERIAL_UNTRUSTED>", 1)[-1].split("</MATERIAL_UNTRUSTED>", 1)[0]
    match = re.search(r"\[(?P<label>课堂|PPT|用户打点|课件|OCR) (?P<value>[^\]]+? · (?P<source>(?:transcript|frame|bookmark|slide|ocr):[^\]\s]+))\]", material)
    if match:
        label, value = match.group("label"), match.group("value")
        return f"- 课堂材料摘要。 [{label} {value}]"
    return "- 材料未提供可引用的来源；待核对。"


class FakeClient:
    def __init__(self, *, usage=True, fail_once_text=None, reject_images=False):
        self.usage = usage
        self.fail_once_text = fail_once_text
        self.reject_images = reject_images
        self.calls = []
        self.lock = threading.Lock()

    def complete(self, model, prompt, images=()):
        with self.lock:
            self.calls.append((model, prompt, tuple(images)))
            if images and self.reject_images:
                raise ImagesRejected("images are not supported")
            if self.fail_once_text and self.fail_once_text in prompt:
                self.fail_once_text = None
                raise RuntimeError("temporary simulated failure")
        answer = _answer_for_prompt(prompt)
        if not self.usage:
            return answer
        return {
            "choices": [{"message": {"content": answer}}],
            "usage": {
                "prompt_tokens": 10,
                "completion_tokens": 3,
                "prompt_tokens_details": {"cached_tokens": 2},
            },
        }


class MaterialAdapterTests(unittest.TestCase):
    def test_legacy_engine_payload_and_optional_material(self):
        material = from_engine_payload(
            "药理学",
            ["[12.50s] 这个是重点", {"text": "病例讨论", "timestamp": 15.2, "source_id": "transcript:case"}],
            [{"timestampMs": 8000, "jpegBase64": "aGVsbG8=", "page_number": 8}],
            [23.0],
            subject_preset="pharmacy",
            recorded_at="2026-12-12T09:00:00+08:00",
            original_video_time=180.5,
            reference_text="课件正文",
        )
        self.assertEqual(material.course_name, "药理学")
        self.assertEqual(material.transcript_segments[0].recorded_time, 12.5)
        self.assertEqual(material.transcript_segments[1].source_id, "transcript:case")
        self.assertEqual(material.frames[0].recorded_time, 8)
        self.assertEqual(material.frames[0].page_number, 8)
        self.assertEqual(material.bookmarks[0].recorded_time, 23)
        self.assertEqual(material.slide_text[0].text, "课件正文")
        self.assertEqual(material.original_video_time, 180.5)
        self.assertIn(material.frames[0].source_id, material.all_source_ids)

    def test_round_trip_and_future_ocr_adapter(self):
        material = LectureMaterial.from_legacy(
            "数学", ["[5s] 定理"], ocr_text=[{"id": "ocr:page-2", "page": 2, "text": "定理内容"}],
            slide_text=[{"page": 2, "text": "标题", "id": "slide:2"}], source_id="lecture:unit-test",
        )
        restored = LectureMaterial.from_dict(material.to_dict())
        self.assertEqual(restored.course_name, material.course_name)
        self.assertEqual(restored.ocr_text[0].page_number, 2)
        self.assertEqual(restored.ocr_text[0].source_id, "ocr:page-2")
        self.assertEqual(restored.digest, material.digest)


class TemplateAndEmphasisTests(unittest.TestCase):
    def test_builtin_templates_and_custom_template_persistence(self):
        registry = TemplateRegistry()
        ids = {item.id for item in registry.list()}
        self.assertEqual(ids, {"standard", "detailed", "cram", "cornell", "pharmacy", "math", "coding"})
        registry.create_custom("lab", "实验模板", "保留实验条件", required_sections=("目的", "条件", "结果"))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "templates.json"
            registry.save(path)
            loaded = TemplateRegistry()
            self.assertEqual(loaded.load(path), 1)
            loaded.update_custom("lab", instructions="条件和单位不得省略")
            self.assertIn("条件和单位", loaded.get("lab").instructions)
        with self.assertRaises(TemplateError):
            registry.create_custom("standard", "覆盖", "不允许")

    def test_emphasis_negation_and_mixed_clauses_keep_exact_quotes(self):
        material = LectureMaterial.from_legacy(
            "课程",
            ["[12s] 这个不考，了解即可；但是考试会考这个实验。", "[23s] 不是重点。"],
        )
        report = EmphasisExtractor().extract(material, include_inferred=False)
        self.assertTrue(report.explicit_exclusion)
        self.assertTrue(report.explicit_emphasis)
        self.assertTrue(any("了解即可" in item.quote for item in report.explicit_exclusion))
        self.assertTrue(any("考试会考" in item.quote for item in report.explicit_emphasis))
        self.assertFalse(any("不是重点" in item.quote for item in report.explicit_emphasis))
        self.assertTrue(all(item.teacher_statement for item in report.findings))

    def test_bookmark_attention_is_labeled_as_ai_inference(self):
        material = LectureMaterial.from_legacy("课程", ["[100s] 一个知识点"], [ ], [105])
        report = EmphasisExtractor().extract(material)
        self.assertEqual(len(report.inferred), 1)
        self.assertFalse(report.inferred[0].teacher_statement)
        self.assertIn("AI 推测", report.inferred[0].source_label())


class CitationAndChunkingTests(unittest.TestCase):
    def setUp(self):
        self.material = LectureMaterial.from_legacy(
            "课程",
            [{"id": "transcript:one", "text": "内容", "timestamp": 755}],
            [{"id": "frame:slide-8", "page": 8, "timestampMs": 10000}],
            [{"id": "bookmark:review", "timestamp": 1395}],
        )

    def test_citation_ids_timestamps_and_pages_are_validated(self):
        report = validate_citations(
            "结论 [课堂 12:35 · transcript:one] [PPT 第 8 页 · frame:slide-8] "
            "[用户打点 23:15 · bookmark:review]",
            self.material,
        )
        self.assertTrue(report.valid)
        invalid = validate_citations(
            "结论 [课堂 99:00 · transcript:one] [PPT 第 9 页 · frame:slide-8] "
            "[课堂 12:35 · transcript:missing]",
            self.material,
        )
        self.assertEqual(invalid.invalid_count, 3)
        self.assertIn("source ID 不存在", invalid.report)

    def test_missing_citations_are_reported_when_required(self):
        report = validate_citations("未经引用的关键结论", self.material, require_citation=True)
        self.assertFalse(report.valid)
        self.assertEqual(report.missing_count, 1)

    def test_time_chunking_preserves_course_tail_and_all_sources(self):
        transcript = [
            {"id": f"transcript:{index}", "text": f"课程内容 {index}", "timestamp": index * 300}
            for index in range(19)
        ]
        material = LectureMaterial.from_legacy("长课", transcript, source_id="lecture:long")
        plan = LectureChunker(max_chars=1200, max_duration_seconds=600).plan(material)
        chunk_sources = {source for chunk in plan.chunks for source in chunk.source_ids}
        self.assertGreaterEqual(len(plan.chunks), 9)
        self.assertEqual(chunk_sources, {item["id"] for item in transcript})
        self.assertEqual(plan.chunks[-1].end_time, 5400)
        self.assertIn("课程内容 18", plan.chunks[-1].text)

    def test_topic_and_oversize_record_boundaries_preserve_source_ids(self):
        material = LectureMaterial.from_legacy(
            "分块",
            ["[0s] 第一部分内容。", "[10s] 接下来讲第二部分。" + ("推导步骤，" * 300)],
        )
        plan = LectureChunker(max_chars=700, max_duration_seconds=1000).plan(material, strategy="topic")
        self.assertGreater(len(plan.chunks), 1)
        self.assertTrue(all(chunk.char_count <= 700 for chunk in plan.chunks))
        all_sources = [source for chunk in plan.chunks for source in chunk.source_ids]
        self.assertEqual(len(set(all_sources)), 2)


class GenerationTests(unittest.TestCase):
    def setUp(self):
        self.prices = {"mock-model": {"input_per_million": 1.0, "output_per_million": 2.0, "currency": "USD"}}

    def _material(self, *, source_id="lecture:one", transcript_id="transcript:one", text="课堂内容", time=10):
        return LectureMaterial.from_legacy(
            "大学课程", [{"id": transcript_id, "text": text, "timestamp": time}], source_id=source_id,
        )

    def test_each_builtin_and_custom_note_style_uses_injected_client(self):
        registry = TemplateRegistry()
        registry.create_custom("my-style", "我的格式", "按我的格式组织", required_sections=("概念", "应用"))
        client = FakeClient()
        generator = NoteGenerator(client, "mock-model", templates=registry, prices=self.prices)
        for template_id in ("standard", "detailed", "cram", "cornell", "pharmacy", "math", "coding", "my-style"):
            with self.subTest(template_id=template_id):
                result = generator.generate(self._material(source_id=f"lecture:{template_id}",
                                                           transcript_id=f"transcript:{template_id}"),
                                            template_id=template_id)
                self.assertEqual(result.template_id, template_id)
                self.assertTrue(result.report)
                self.assertTrue(result.citation_validation.valid)

    def test_api_usage_cost_and_missing_usage_estimation(self):
        tracker = UsageTracker(task_id="usage-a", model="mock-model", prices=self.prices)
        started = tracker.start_request()
        tracker.record_success({
            "choices": [{"message": {"content": "四个输出字符"}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50,
                      "prompt_tokens_details": {"cached_tokens": 12}},
        }, "prompt", started_at=started)
        result = tracker.snapshot().to_dict()
        self.assertEqual(result["usage_source"], "provider")
        self.assertEqual(result["cached_token_count"], 12)
        self.assertAlmostEqual(result["cost"], 0.0002)

        estimated = UsageTracker(task_id="usage-b", model="mock-model", prices=self.prices)
        started = estimated.start_request()
        estimated.record_success("generated output", "a prompt", started_at=started)
        self.assertEqual(estimated.snapshot().to_dict()["usage_source"], "estimated")
        self.assertTrue(estimated.snapshot().to_dict()["cost_is_estimate"])

        unknown = UsageTracker(task_id="usage-c", model="unpriced")
        self.assertIsNone(unknown.snapshot().to_dict()["cost"])
        self.assertIn("未知", unknown.snapshot().to_dict()["cost_unknown_reason"])
        self.assertEqual(ModelPrice(1, 2, "RMB").currency, "CNY")

    def test_image_unavailable_falls_back_to_text_and_warns(self):
        material = LectureMaterial.from_legacy("无图课程", frames=[{"timestampMs": 10000}])
        client = FakeClient()
        result = NoteGenerator(client, "mock-model", prices=self.prices).generate(material, images_enabled=True)
        self.assertTrue(result.report)
        self.assertTrue(any("图片不可用" in warning for warning in result.warnings))
        self.assertTrue(all(not images for _, _, images in client.calls))

    def test_image_rejection_retries_plain_text_without_extra_client(self):
        material = self._material()
        material = LectureMaterial.from_legacy(
            material.course_name,
            [{"id": "transcript:one", "text": "课堂内容", "timestamp": 10}],
            frames=[{"id": "frame:visual", "page": 8, "timestampMs": 10000, "jpegBase64": "aGVsbG8="}],
            source_id=material.source_id,
        )
        client = FakeClient(reject_images=True)
        result = NoteGenerator(client, "mock-model", prices=self.prices).generate(material)
        self.assertTrue(any(images for _, _, images in client.calls))
        self.assertTrue(any("图片请求被服务拒绝" in warning for warning in result.warnings))
        self.assertEqual(result.usage["image_count"], 1)
        self.assertTrue(result.citation_validation.valid)

    def test_failed_chunk_can_be_retried_independently(self):
        material = LectureMaterial.from_legacy(
            "长课",
            [
                {"id": "transcript:ok", "text": "正常内容", "timestamp": 0},
                {"id": "transcript:retry", "text": "TEMPORARY_FAIL 内容", "timestamp": 10},
            ],
            source_id="lecture:retry",
        )
        client = FakeClient(fail_once_text="TEMPORARY_FAIL")
        generator = NoteGenerator(client, "mock-model", chunker=LectureChunker(max_chars=1000,
                                   max_duration_seconds=5, topic_gap_seconds=100), prices=self.prices)
        result = generator.generate(material)
        self.assertEqual(len(result.failed_chunks), 1)
        failed_id = result.failed_chunks[0].chunk_id
        calls_before = len(client.calls)
        generator.retry_failed(result, [failed_id])
        self.assertEqual(len(result.failed_chunks), 0)
        self.assertTrue(result.complete)
        self.assertEqual(len(client.calls), calls_before + 2)

    def test_successful_chunks_and_final_merge_are_cached_with_scope_isolation(self):
        client = FakeClient()
        generator = NoteGenerator(client, "mock-model", prices=self.prices)
        material = self._material()
        first = generator.generate(material, task_id="cache-first")
        count = len(client.calls)
        second = generator.generate(material, task_id="cache-second")
        self.assertEqual(len(client.calls), count)
        self.assertEqual(second.usage["request_count"], 0)
        self.assertGreaterEqual(second.usage["cache_hit_count"], 2)
        isolated = self._material(source_id="lecture:other", transcript_id="transcript:other")
        third = generator.generate(isolated, task_id="cache-other")
        self.assertGreater(len(client.calls), count)
        self.assertNotEqual(first.task_id, third.task_id)
        self.assertGreater(third.usage["request_count"], 0)

    def test_progress_and_cancellation(self):
        material = self._material()
        token = CancellationToken()
        events = []

        def on_progress(event):
            events.append(event["event"])
            if event["event"] == "chunk_started":
                token.cancel()

        client = FakeClient()
        result = NoteGenerator(client, "mock-model").generate(material, cancellation=token, progress=on_progress)
        self.assertTrue(result.cancelled)
        self.assertEqual(result.pending_chunks[0].status, "pending")
        self.assertEqual(client.calls, [])
        self.assertIn("generation_partial", events)

    def test_concurrent_tasks_keep_usage_and_cache_namespaces_independent(self):
        client = FakeClient()
        generator = NoteGenerator(client, "mock-model", prices=self.prices)
        materials = [self._material(source_id=f"lecture:{index}", transcript_id=f"transcript:{index}")
                     for index in range(4)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda pair: generator.generate(pair[1], task_id=pair[0]),
                                    enumerate(materials)))
        self.assertEqual({item.task_id for item in results}, {0, 1, 2, 3})
        self.assertTrue(all(item.usage["request_count"] >= 2 for item in results))
        self.assertTrue(all(item.usage["task_id"] == item.task_id for item in results))
        self.assertEqual(len(client.calls), 8)


if __name__ == "__main__":
    unittest.main()
