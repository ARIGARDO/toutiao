"""Deterministic tokenizer-aware chunks with parent/source offsets."""
from dataclasses import dataclass
from hashlib import sha256
import json
from .news_loader import Document


@dataclass(frozen=True)
class Chunk:
    index: int
    start: int
    end: int
    text: str
    encoded_text: str
    source_spans: tuple[tuple[int, int], ...]
    revision: str


class Chunker:
    def __init__(self, tokenizer, target=256, overlap=48, max_input=512):
        if any(type(value) is not int for value in (target, overlap, max_input)):
            raise ValueError("Token limits must be integers")
        if not 0 <= overlap < target < max_input:
            raise ValueError("Require 0 <= overlap < target < max_input")
        self.tokenizer = tokenizer
        self.target = target
        self.overlap = overlap
        self.max_input = max_input

    def count(self, text, *, special=False):
        return len(self.tokenizer(text, add_special_tokens=special, truncation=False, verbose=False)["input_ids"])

    def split(self, document: Document):
        title = document.title + "\n"
        if self.count(title, special=True) >= self.max_input:
            raise ValueError("Title exceeds encoder budget")
        text = document.clean.text
        chunks = []
        start = 0
        while start < len(text):
            low, high = start + 1, len(text)
            end = start
            while low <= high:
                candidate = (low + high) // 2
                body = text[start:candidate]
                fits = (self.count(body) <= self.target
                        and self.count(title + body, special=True) <= self.max_input)
                if fits:
                    end = candidate
                    low = candidate + 1
                else:
                    high = candidate - 1
            if end <= start:
                raise ValueError("No body token fits after title")
            # Prefer paragraph, sentence, then phrase boundary, before character fallback.
            if end < len(text):
                for separators in (None, "。！？.!?", "；;，, "):
                    positions = ([x for x in document.clean.paragraph_breaks if start < x <= end]
                                 if separators is None else
                                 [i + 1 for i in range(start, end) if text[i] in separators])
                    if positions and positions[-1] > start + (end - start) // 2:
                        end = positions[-1]
                        break
            body = text[start:end]
            config = [document.revision, self.target, self.overlap, self.max_input, start, end, body]
            revision = sha256(json.dumps(config, ensure_ascii=False).encode()).hexdigest()
            chunks.append(Chunk(len(chunks), start, end, body, title + body,
                                document.clean.spans[start:end], revision))
            if end == len(text):
                break
            # Find longest suffix within overlap token budget, always advance.
            low, high = start + 1, end
            while low < high:
                middle = (low + high) // 2
                if self.count(text[middle:end]) <= self.overlap:
                    high = middle
                else:
                    low = middle + 1
            start = max(start + 1, low)
        return chunks
