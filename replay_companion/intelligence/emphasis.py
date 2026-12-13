"""Deterministic extraction of teacher emphasis and exclusions."""

from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from typing import Iterable, Optional

from .models import Bookmark, LectureMaterial, TranscriptSegment, format_timestamp


@dataclass(frozen=True)
class EmphasisFinding:
    id: str
    kind: str
    quote: str
    recorded_time: Optional[float]
    source_id: str
    confidence: float
    rationale: str
    bookmark_ids: tuple[str, ...] = ()

    @property
    def teacher_statement(self) -> bool:
        return self.kind in {"explicit_emphasis", "explicit_exclusion"}

    def to_dict(self) -> dict:
        return asdict(self)

    def source_label(self) -> str:
        if self.kind == "explicit_emphasis":
            prefix = "老师明确强调"
        elif self.kind == "explicit_exclusion":
            prefix = "老师明确排除"
        elif self.kind == "uncertain":
            prefix = "待核对"
        else:
            prefix = "AI 推测重点"
        return f"{prefix} · {format_timestamp(self.recorded_time)} · {self.source_id}"


@dataclass(frozen=True)
class EmphasisReport:
    findings: tuple[EmphasisFinding, ...]

    @property
    def explicit_emphasis(self) -> tuple[EmphasisFinding, ...]:
        return tuple(item for item in self.findings if item.kind == "explicit_emphasis")

    @property
    def explicit_exclusion(self) -> tuple[EmphasisFinding, ...]:
        return tuple(item for item in self.findings if item.kind == "explicit_exclusion")

    @property
    def inferred(self) -> tuple[EmphasisFinding, ...]:
        return tuple(item for item in self.findings if item.kind == "ai_inferred")

    def to_dict(self) -> dict:
        return {
            "findings": [item.to_dict() for item in self.findings],
            "explicit_emphasis": [item.to_dict() for item in self.explicit_emphasis],
            "explicit_exclusion": [item.to_dict() for item in self.explicit_exclusion],
            "inferred": [item.to_dict() for item in self.inferred],
        }

    def as_prompt_text(self) -> str:
        if not self.findings:
            return ""
        rows = []
        for finding in self.findings:
            quote = finding.quote.replace("\n", " ").strip()
            if finding.kind == "explicit_emphasis":
                label = "老师明确强调"
            elif finding.kind == "explicit_exclusion":
                label = "老师明确排除"
            elif finding.kind == "uncertain":
                label = "待核对"
            else:
                label = "AI 推测重点（不是老师原话）"
            rows.append(f"- {label} | {quote!r} | [课堂 {format_timestamp(finding.recorded_time)} · {finding.source_id}]")
        return "\n".join(rows)


class EmphasisExtractor:
    """Recognize emphasis without treating negated statements as positive."""

    _UNCERTAIN = re.compile(
        r"不一定|不容易考|不太会考|不能说|未必|可能|也许|不确定|说不准|不知道|不是说|并非|不是不|会不会|[？?]|吗|是不是|不见得"
    )
    _EXCLUSION = re.compile(
        r"(?:不考(?:察)?|不会考|不作为考点|了解即可|非重点|不是重点|不一定是重点|不是本节重点|"
        r"(?:不用|不要)(?:记|掌握)|不要求(?:掌握)?|"
        r"不需要(?:记|掌握)|不必(?:记|掌握)|不纳入考核|不作要求|仅作了解)"
    )
    _POSITIVE = re.compile(
        r"(?:这个是重点|这是重点|这里是重点|本节重点是|这一部分是重点|考试会考|会考|必考|高频考点|"
        r"一定要记住|务必记住|牢记|注意(?:一下)?|关键点|容易考(?:选择题)?|大家要记住|需要掌握|要求掌握|"
        r"(?<!不)重点(?:内容)?(?=[:：是，,。！？]|$))"
    )

    def extract(self, material: LectureMaterial, *, include_inferred: bool = True) -> EmphasisReport:
        findings: list[EmphasisFinding] = []
        for segment in material.transcript_segments:
            findings.extend(self._segment_findings(segment))
        if include_inferred:
            findings.extend(self._inferred_findings(material, findings))
        return EmphasisReport(tuple(self._deduplicate(findings)))

    def _segment_findings(self, segment: TranscriptSegment) -> list[EmphasisFinding]:
        text = segment.text.strip()
        if not text:
            return []
        findings: list[EmphasisFinding] = []
        clauses = [clause.strip() for clause in re.split(r"(?<=[。！？；;，,])", text) if clause.strip()]
        for clause_index, clause in enumerate(clauses):
            exclusions = list(self._EXCLUSION.finditer(clause))
            positives = list(self._POSITIVE.finditer(clause))
            source_id = segment.source_id or segment.id
            if self._UNCERTAIN.search(clause) and re.search(r"考|重点|掌握|记住", clause):
                findings.append(EmphasisFinding(
                    f"emphasis:uncertain:{source_id}:{clause_index}", "uncertain",
                    clause, segment.recorded_time, source_id, 0.0, "语气或否定范围待核对。",
                ))
                continue
            if exclusions:
                findings.append(EmphasisFinding(
                    id=f"emphasis:exclude:{source_id}:{clause_index}",
                    kind="explicit_exclusion",
                    quote=clause,
                    recorded_time=segment.recorded_time,
                    source_id=source_id,
                    confidence=0.99,
                    rationale=f"命中老师明确排除/了解即可表达：{exclusions[0].group(0)}。",
                ))
                continue
            if positives:
                findings.append(EmphasisFinding(
                    id=f"emphasis:include:{source_id}:{clause_index}",
                    kind="explicit_emphasis",
                    quote=clause,
                    recorded_time=segment.recorded_time,
                    source_id=source_id,
                    confidence=0.98,
                    rationale=f"命中课堂强调表达：{positives[0].group(0)}。",
                ))
        return findings

    def _inferred_findings(
        self,
        material: LectureMaterial,
        explicit: Iterable[EmphasisFinding],
    ) -> list[EmphasisFinding]:
        explicit_sources = {item.source_id for item in explicit}
        inferred: list[EmphasisFinding] = []
        for bookmark in material.bookmarks:
            nearest = self._nearest_segment(material.transcript_segments, bookmark)
            if nearest is None or nearest.source_id in explicit_sources:
                continue
            bookmark_label = bookmark.label or bookmark.note or "用户打点"
            inferred.append(EmphasisFinding(
                id=f"emphasis:inferred:{bookmark.source_id}:{nearest.source_id}",
                kind="ai_inferred",
                quote=nearest.text,
                recorded_time=nearest.recorded_time,
                source_id=nearest.source_id or nearest.id,
                confidence=min(0.85, 0.55 + max(0.0, bookmark.weight) * 0.1),
                rationale=f"用户在 {format_timestamp(bookmark.recorded_time)} 打点（{bookmark_label}）；这是 AI 推测，不是老师明确原话。",
                bookmark_ids=(bookmark.source_id or bookmark.id,),
            ))
        return inferred

    @staticmethod
    def _nearest_segment(segments: Iterable[TranscriptSegment], bookmark: Bookmark) -> Optional[TranscriptSegment]:
        candidates = [item for item in segments if item.recorded_time is not None and bookmark.recorded_time is not None]
        if not candidates:
            return None
        return min(candidates, key=lambda item: abs(item.recorded_time - bookmark.recorded_time)) \
            if min(abs(item.recorded_time - bookmark.recorded_time) for item in candidates) <= 90 else None

    @staticmethod
    def _deduplicate(findings: Iterable[EmphasisFinding]) -> list[EmphasisFinding]:
        result: list[EmphasisFinding] = []
        seen: set[str] = set()
        for finding in findings:
            if finding.id in seen:
                continue
            seen.add(finding.id)
            result.append(finding)
        return result
