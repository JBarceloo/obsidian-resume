"""Full-text (BM25) and metadata search over the vault index (SPEC §8.1, §8.5, §8.7).

The server only ranks candidates and explains why they matched; deciding whether
a relation really exists is the active model's job after reading the notes.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from ..models import SOURCE_NOTE_TYPES
from .index import NoteRecord, VaultIndex, fold, tokenize

_K1 = 1.4
_B = 0.75
_SNIPPET_RADIUS = 110
# Notes that are never relation candidates: raw transcripts are evidence, not knowledge.
# Evidence and navigation notes are never "related knowledge"; hubs still count as duplicates.
_NON_CANDIDATE_TYPES = {*SOURCE_NOTE_TYPES, "topic"}
_NON_DUPLICATE_TYPES = set(SOURCE_NOTE_TYPES)


@dataclass
class SearchHit:
    record: NoteRecord
    score: float
    reasons: list[str] = field(default_factory=list)
    snippet: str = ""


@dataclass
class DuplicateCandidate:
    record: NoteRecord
    kind: str  # exact_name | similar_name | overlapping_name | same_concepts
    similarity: float
    matched: str


class SearchEngine:
    def __init__(self, index: VaultIndex) -> None:
        self._index = index

    # ---------------------------------------------------------------- search
    def search(
        self,
        query: str,
        *,
        folders: list[str] | None = None,
        tags: list[str] | None = None,
        note_types: list[str] | None = None,
        limit: int = 10,
        exclude_paths: set[str] | None = None,
    ) -> list[SearchHit]:
        self._index.refresh()
        records = self._filter(folders, tags, note_types, exclude_paths)
        terms = tokenize(query)
        scores = self._bm25(terms, records)
        hits = []
        for record in records:
            score = scores.get(record.path, 0.0)
            name_bonus = _name_bonus(query, record)
            if score <= 0 and not name_bonus:
                continue
            reasons = []
            if name_bonus:
                reasons.append("title or alias matches the query")
            matched = sorted({t for t in terms if record.terms.get(t)})
            if matched:
                reasons.append("terms: " + ", ".join(matched[:8]))
            hits.append(SearchHit(record, score + name_bonus, reasons, snippet(record.body, terms)))
        hits.sort(key=lambda h: (-h.score, h.record.path))
        return hits[:limit]

    def _filter(
        self,
        folders: list[str] | None,
        tags: list[str] | None,
        note_types: list[str] | None,
        exclude_paths: set[str] | None,
    ) -> list[NoteRecord]:
        folder_prefixes = [f.strip("/") + "/" for f in folders or [] if f.strip("/")]
        wanted_tags = {fold(t.lstrip("#")) for t in tags or []}
        wanted_types = set(note_types or [])
        excluded = exclude_paths or set()
        result = []
        for record in self._index.records():
            if record.path in excluded:
                continue
            if folder_prefixes and not any(record.path.startswith(p) for p in folder_prefixes):
                continue
            if wanted_tags and not any(
                fold(t) == w or fold(t).startswith(w + "/")
                for t in record.tags
                for w in wanted_tags
            ):
                continue
            if wanted_types and (record.note_type or "note") not in wanted_types:
                continue
            result.append(record)
        return result

    @staticmethod
    def _bm25(terms: list[str], records: list[NoteRecord]) -> dict[str, float]:
        if not terms or not records:
            return {}
        n_docs = len(records)
        avg_length = sum(r.length for r in records) / n_docs or 1.0
        scores: dict[str, float] = {}
        for term, query_weight in Counter(terms).items():
            df = sum(1 for r in records if r.terms.get(term))
            if not df:
                continue
            idf = math.log(1 + (n_docs - df + 0.5) / (df + 0.5))
            for record in records:
                tf = record.terms.get(term, 0)
                if not tf:
                    continue
                norm = tf * (_K1 + 1) / (tf + _K1 * (1 - _B + _B * record.length / avg_length))
                scores[record.path] = scores.get(record.path, 0.0) + idf * norm * query_weight
        return scores

    # --------------------------------------------------------------- related
    def related(
        self,
        *,
        title: str,
        summary: str,
        concepts: list[str],
        limit: int,
        exclude_paths: set[str] | None = None,
        topics: list[str] | None = None,
    ) -> tuple[list[SearchHit], dict[str, list[str]]]:
        """Rank notes related to a new document and map each concept to existing notes.

        Returns ``(candidates, concept_matches)`` where ``concept_matches`` maps a
        concept to the paths of notes named after it (empty list: no note yet).
        """
        self._index.refresh()
        excluded = set(exclude_paths or ())
        records = [
            r
            for r in self._filter(None, None, None, excluded)
            if r.note_type not in _NON_CANDIDATE_TYPES
        ]
        concept_keys = {fold(c): c for c in concepts if c.strip()}
        concept_matches: dict[str, list[str]] = {c: [] for c in concept_keys.values()}
        topic_keys = {fold(_topic_name(t)): _topic_name(t) for t in topics or [] if t.strip()}
        query = " ".join([title, title, summary, *concepts, *concepts])
        terms = tokenize(query)
        bm25 = self._bm25(terms, records)
        top = max(bm25.values(), default=0.0) or 1.0
        hits: list[SearchHit] = []
        for record in records:
            reasons: list[str] = []
            names = {fold(n) for n in record.names}
            exact = [concept_keys[k] for k in concept_keys if k in names]
            for concept in exact:
                concept_matches[concept].append(record.path)
                reasons.append(f"note for concept '{concept}'")
            record_concepts = {fold(c) for c in record.list_property("concepts")}
            shared = sorted(concept_keys[k] for k in concept_keys if k in record_concepts)
            if shared:
                reasons.append("shares concepts: " + ", ".join(shared))
            mentioned = [
                concept_keys[k]
                for k in concept_keys
                if k not in names and k not in record_concepts and _mentions(record, k)
            ]
            if mentioned:
                reasons.append("mentions: " + ", ".join(mentioned[:5]))
            record_topics = {fold(_topic_name(t)) for t in record.list_property("topics")}
            same_topic = sorted(topic_keys[k] for k in topic_keys if k in record_topics)
            if same_topic:
                reasons.append("same topic: " + ", ".join(same_topic))
            text_score = bm25.get(record.path, 0.0) / top
            matched_terms = sorted({t for t in terms if record.terms.get(t)})
            if text_score >= 0.15 and matched_terms:
                reasons.append("text overlap: " + ", ".join(matched_terms[:8]))
            score = (
                0.45 * text_score
                + 0.35 * min(1.0, len(exact))
                + 0.15 * min(1.0, len(shared) / 2)
                + 0.05 * min(1.0, len(mentioned) / 2)
                + 0.10 * min(1.0, len(same_topic))
            )
            if not reasons or score < 0.05:
                continue
            hits.append(SearchHit(record, round(score, 3), reasons, snippet(record.body, terms)))
        hits.sort(key=lambda h: (-h.score, h.record.path))
        return hits[:limit], concept_matches

    def existing_topics(self) -> list[str]:
        """Titles of the topic hubs in the vault, for the agent to reuse."""
        self._index.refresh()
        return sorted({r.title for r in self._index.records() if r.note_type == "topic"}, key=fold)

    # ------------------------------------------------------------ duplicates
    def duplicates(
        self,
        *,
        title: str,
        aliases: list[str],
        concepts: list[str],
        threshold: float,
        limit: int = 10,
        note_types: set[str] | None = None,
    ) -> list[DuplicateCandidate]:
        """Possible duplicates of a note about to be created. Never deletes or merges."""
        self._index.refresh()
        wanted = {fold(n) for n in [title, *aliases] if n.strip()}
        wanted_concepts = {fold(c) for c in concepts if c.strip()}
        found: dict[str, DuplicateCandidate] = {}

        def offer(candidate: DuplicateCandidate) -> None:
            current = found.get(candidate.record.path)
            if current is None or candidate.similarity > current.similarity:
                found[candidate.record.path] = candidate

        for record in self._index.records():
            if record.note_type in _NON_DUPLICATE_TYPES:
                continue
            if note_types is not None and record.note_type not in note_types:
                continue
            for name in record.names:
                key = fold(name)
                for wanted_key in wanted:
                    if key == wanted_key:
                        offer(DuplicateCandidate(record, "exact_name", 1.0, name))
                        continue
                    if tokenize(key) and tokenize(key) == tokenize(wanted_key):
                        offer(DuplicateCandidate(record, "similar_name", 0.95, name))
                        continue
                    ratio = SequenceMatcher(None, key, wanted_key).ratio()
                    if ratio >= threshold:
                        offer(DuplicateCandidate(record, "similar_name", round(ratio, 3), name))
                        continue
                    overlap = _jaccard(set(tokenize(key)), set(tokenize(wanted_key)))
                    if overlap >= 0.6:
                        offer(
                            DuplicateCandidate(
                                record, "overlapping_name", round(overlap * 0.9, 3), name
                            )
                        )
            if wanted_concepts and record.note_type == "concept":
                overlap = _jaccard(
                    wanted_concepts, {fold(c) for c in record.list_property("concepts")}
                )
                if overlap >= 0.6:
                    offer(DuplicateCandidate(record, "same_concepts", round(overlap * 0.8, 3), ""))
        ranked = sorted(found.values(), key=lambda d: (-d.similarity, d.record.path))
        return ranked[:limit]


def snippet(body: str, terms: list[str]) -> str:
    """Short excerpt around the first matching term (single line)."""
    text = re.sub(r"\s+", " ", body).strip()
    if not text:
        return ""
    folded = fold(text)
    # fold() keeps length for most scripts; fall back to the start if it does not.
    position = -1
    if len(folded) == len(text):
        for term in terms:
            match = re.search(rf"\b{re.escape(term)}", folded)
            if match and (position < 0 or match.start() < position):
                position = match.start()
    start = max(0, position - _SNIPPET_RADIUS) if position >= 0 else 0
    end = min(len(text), start + 2 * _SNIPPET_RADIUS)
    excerpt = text[start:end].strip()
    return ("…" if start > 0 else "") + excerpt + ("…" if end < len(text) else "")


def _name_bonus(query: str, record: NoteRecord) -> float:
    key = fold(query)
    if not key:
        return 0.0
    names = [fold(n) for n in record.names]
    if key in names:
        return 3.0
    if any(key in n or n in key for n in names if len(n) > 3):
        return 1.0
    return 0.0


def _mentions(record: NoteRecord, concept_key: str) -> bool:
    tokens = tokenize(concept_key)
    return bool(tokens) and all(record.terms.get(t) for t in tokens)


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _topic_name(value: str) -> str:
    """Topic name from a property value: ``[[AI]]``, ``[[path/AI|AI]]`` or ``AI``."""
    text = value.strip().removeprefix("[[").removesuffix("]]").split("|")[0]
    return text.rsplit("/", 1)[-1].removesuffix(".md").strip()
