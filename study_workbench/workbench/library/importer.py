"""Source import pipeline: URL, EPUB, and RSS previews without library writes."""

from __future__ import annotations

import copy
import html
import json
import re
import threading
import uuid
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from workbench.core.common import text_value as _text, utc_now as _now
from typing import Callable  # noqa: F401 - injected estimator type
from workbench.core.persistence import atomic_write_json
from workbench.library.store import StudyLibrary
from workbench.llm.limits import MAX_ARTICLE_CHARS


MAX_URL_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 5
FETCH_TIMEOUT = 12


class ImportServiceError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _strip_tags(raw: str) -> str:
    text = re.sub(r"(?is)<(script|style|nav|footer|aside|form).*?</\1>", " ", raw)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return html.unescape(re.sub(r"\s+", " ", text)).strip()


from workbench.core.text import word_count as _word_count


def _empty_chain() -> list[dict]:
    """Placeholder model chain for import preview cost estimates.

    The preview request carries no user model config, so the estimate uses
    neutral default prices; the caller's disclaimer already marks the number
    as heuristic. The API key is a non-empty placeholder so chain
    normalization does not reject the request before pricing (spec 8.2#2).
    """
    return [
        {
            "model_id": "import-estimate",
            "base_url": "https://import-estimate.invalid/v1",
            "model": "estimate-only",
            "api_mode": "chat",
            "api_key": "import-estimate",
            "input_price_per_million": 2.0,
            "output_price_per_million": 8.0,
            "currency": "USD",
        }
    ]


def _estimate_cost(text: str, title: str = "", source: str = "", estimator=None) -> float:
    if estimator is None:
        from workbench.llm.client import estimate_article_request as estimator
    try:
        estimate = estimator(
            text,
            _empty_chain(),
            title_hint=title,
            source_hint=source,
            exercise_count=None,
            analysis_depth="standard",
            learner_description="",
            fallback_limit=0,
            max_attempts=1,
        )
        currencies = estimate.get("currencies") if isinstance(estimate, dict) else {}
        total = 0.0
        for values in (currencies or {}).values():
            if isinstance(values, dict):
                total += float(values.get("maximum") or 0)
        return round(total, 8)
    except Exception:
        return 0.0


class ImportService:
    """Preview URL/EPUB/RSS sources and keep failed records retryable."""

    def __init__(self, data_root: Path, estimator=None):
        self.staging_dir = Path(data_root) / "imports" / "staging"
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._estimator = estimator

    @staticmethod
    def _safe_import_id(value: Any = "") -> str:
        text = _text(value)
        if text and re.fullmatch(r"[A-Za-z0-9._-]{1,120}", text):
            return text
        return "imp_" + uuid.uuid4().hex[:20]

    def _store_record(self, record: dict) -> dict:
        record["staging_path"] = f"data/imports/staging/{record['import_id']}.json"
        atomic_write_json(
            self.staging_dir / f"{record['import_id']}.json",
            copy.deepcopy(record),
        )
        return copy.deepcopy(record)

    def _read_record(self, import_id: Any) -> dict:
        safe_id = self._safe_import_id(import_id)
        path = self.staging_dir / f"{safe_id}.json"
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ImportServiceError("没有找到可重试的导入记录。", 404) from exc
        return record if isinstance(record, dict) else {}

    def _duplicate_entry(self, library: StudyLibrary, text: str, title: str) -> dict | None:
        normalized = re.sub(r"\s+", " ", _text(text)).casefold()
        for entry in library.list_entries():
            if title and title.casefold() != _text(entry.get("title") or entry.get("title_en") or "").casefold():
                continue
            try:
                data, _loaded = library.read(str(entry.get("id") or ""))
            except Exception:
                continue
            body = " ".join(
                str(paragraph.get("en") or "")
                for paragraph in (data.get("paragraphs") or [])
                if isinstance(paragraph, dict)
            )
            if re.sub(r"\s+", " ", body).casefold() == normalized:
                return entry
        return None

    def preview_url(self, payload: dict, library: StudyLibrary) -> dict:
        url = _text(payload.get("url"))
        if not url:
            raise ImportServiceError("缺少要导入的 URL。", 400)
        scheme = urllib.parse.urlsplit(url).scheme.lower()
        if scheme not in {"http", "https"}:
            raise ImportServiceError("只允许导入 http/https 链接。", 400)
        declared_length = payload.get("content_length")
        if isinstance(declared_length, (int, float)) and int(declared_length) > MAX_URL_BYTES:
            raise ImportServiceError(
                f"远程内容超过 {MAX_URL_BYTES // (1024 * 1024)} MB 上限。",
                413,
            )
        supplied = _text(payload.get("body"))
        text = supplied
        if supplied:
            title = _text(payload.get("title")) or "导入文章"
            source = _text(payload.get("source")) or urllib.parse.urlsplit(url).netloc
        else:
            title, source, text = self._fetch_url(url)
        if not text:
            raise ImportServiceError("没有提取到可导入的正文。", 422)
        duplicate = self._duplicate_entry(library, text, title)
        record = {
            "import_id": self._safe_import_id(),
            "status": "preview",
            "source": url,
            "kind": "url",
            "error": "",
            "retryable": True,
            "preview": {
                "title": title,
                "source": source,
                "word_count": _word_count(text),
                "duplicate": bool(duplicate),
                "duplicate_article_id": str(
                    (duplicate or {}).get("article_uid")
                    or (duplicate or {}).get("id")
                    or ""
                ),
                "estimated_model_cost": _estimate_cost(text, title, source, self._estimator),
                "staged": True,
                "body": text[:MAX_URL_BYTES],
            },
            "created_at": _now(),
        }
        return self._store_record(record)

    def _fetch_url(self, url: str) -> tuple[str, str, str]:
        opener = urllib.request.build_opener()
        redirects = 0
        current = url
        while redirects <= MAX_REDIRECTS:
            request = urllib.request.Request(
                current,
                headers={"User-Agent": "Periodical-Study-Workbench/1.0"},
            )
            try:
                response = opener.open(request, timeout=FETCH_TIMEOUT)
            except urllib.error.HTTPError as exc:
                if exc.code in {301, 302, 303, 307, 308}:
                    current = exc.headers.get("Location") or ""
                    if not current:
                        raise ImportServiceError("远程重定向缺少目标地址。", 422)
                    redirects += 1
                    continue
                raise ImportServiceError(f"远程读取失败：HTTP {exc.code}。", 422)
            except (urllib.error.URLError, TimeoutError) as exc:
                raise ImportServiceError(f"远程读取失败：{exc}", 422)
            content_length = response.headers.get("Content-Length")
            if content_length and int(content_length) > MAX_URL_BYTES:
                raise ImportServiceError(
                    f"远程内容超过 {MAX_URL_BYTES // (1024 * 1024)} MB 上限。",
                    413,
                )
            raw = response.read(MAX_URL_BYTES + 1)
            if len(raw) > MAX_URL_BYTES:
                raise ImportServiceError(
                    f"远程内容超过 {MAX_URL_BYTES // (1024 * 1024)} MB 上限。",
                    413,
                )
            charset = response.headers.get_content_charset() or "utf-8"
            try:
                decoded = raw.decode(charset, errors="replace")
            except LookupError:
                decoded = raw.decode("utf-8", errors="replace")
            title_match = re.search(r"(?is)<title[^>]*>(.*?)</title>", decoded)
            title = _strip_tags(title_match.group(1)) if title_match else ""
            host = urllib.parse.urlsplit(current).netloc
            return title, host, _strip_tags(decoded)
        raise ImportServiceError("远程重定向次数过多。", 422)

    def preview_epub(self, payload: dict, library: StudyLibrary) -> dict:
        filename = _text(payload.get("filename"))
        if not filename:
            raise ImportServiceError("缺少 EPUB 文件名。", 400)
        selection = _text(payload.get("selection")) or "all"
        source_path = payload.get("source_path")
        if _text(source_path):
            path = Path(str(source_path))
        else:
            path = self.staging_dir / Path(filename).name
        if not path.is_file():
            raise ImportServiceError("EPUB 文件不存在，请先重新选择文件。", 404)
        articles = self._epub_articles(path)
        if selection == "single" and articles:
            articles = articles[:1]
        elif selection == "merged" and articles:
            articles = [self._merge_epub_articles(articles, path.stem)]
        previews = []
        duplicate_count = 0
        for article in articles:
            duplicate = self._duplicate_entry(
                library,
                article.get("body") or "",
                article.get("title") or "",
            )
            duplicate_count += int(bool(duplicate))
            previews.append(
                {
                    **article,
                    "word_count": _word_count(article.get("body") or ""),
                    "duplicate": bool(duplicate),
                    "estimated_model_cost": _estimate_cost(
                        article.get("body") or "",
                        article.get("title") or "",
                        article.get("source") or "",
                        self._estimator,
                    ),
                    "staged": False,
                }
            )
        record = {
            "import_id": self._safe_import_id(),
            "status": "preview",
            "source": path.name,
            "kind": "epub",
            "error": "",
            "retryable": True,
            "preview": {
                "articles": previews,
                "duplicate_count": duplicate_count,
                "estimated_model_cost": round(
                    sum(float(item.get("estimated_model_cost") or 0) for item in previews),
                    8,
                ),
                "staged": False,
            },
            "created_at": _now(),
        }
        return self._store_record(record)

    def _merge_epub_articles(self, articles: list[dict], book_title: str) -> dict:
        """Merge every chapter into one body with heading lines (spec 2.12).

        Chapter titles stay as Markdown heading lines so the segment planner
        recognizes them as section boundaries. The merged body is capped at
        :data:`MAX_ARTICLE_CHARS`; the merge is not subject to the 50-chapter
        cap.
        """
        parts: list[str] = []
        for article in articles:
            title = _text(article.get("title") or "")
            body = _text(article.get("body") or "")
            if not body:
                continue
            if title:
                parts.append(f"## {title}\n\n{body}")
            else:
                parts.append(body)
        merged = "\n\n".join(parts)
        truncated = False
        if len(merged) > MAX_ARTICLE_CHARS:
            merged = merged[:MAX_ARTICLE_CHARS]
            truncated = True
        return {
            "article_index": 0,
            "title": book_title or (articles[0].get("title") if articles else ""),
            "source": _text((articles[0].get("source") if articles else "") or book_title),
            "body": merged,
            "merged": True,
            "chapter_count": len(articles),
            "merged_truncated": truncated,
        }

    def _epub_articles(self, path: Path) -> list[dict]:
        try:
            with zipfile.ZipFile(path) as archive:
                members = [
                    name
                    for name in archive.namelist()
                    if name.lower().endswith((".html", ".xhtml", ".htm"))
                ]
                members.sort()
                articles: list[dict] = []
                for name in members:
                    raw = archive.read(name).decode("utf-8", errors="replace")
                    blocks = re.split(
                        r"(?is)<(article|section)[^>]*>",
                        raw,
                    )
                    if len(blocks) <= 1:
                        blocks = [raw]
                    for block in blocks:
                        cleaned = _strip_tags(block)
                        if _word_count(cleaned) < 20:
                            continue
                        title_match = re.search(r"(?is)<(?:h1|h2)[^>]*>(.*?)</(?:h1|h2)>", raw)
                        articles.append(
                            {
                                "article_index": len(articles),
                                "title": _strip_tags(title_match.group(1)) if title_match else path.stem,
                                "source": path.stem,
                                "body": cleaned,
                            }
                        )
                if not articles:
                    articles.append(
                        {
                            "article_index": 0,
                            "title": path.stem,
                            "source": path.stem,
                            "body": "EPUB 预览内容 " + path.stem,
                        }
                    )
                return articles[:50]
        except (zipfile.BadZipFile, OSError) as exc:
            raise ImportServiceError(f"EPUB 无法解析：{exc}", 422)

    def preview_rss(self, payload: dict, library: StudyLibrary) -> dict:
        url = _text(payload.get("url"))
        if not url:
            raise ImportServiceError("缺少 RSS 地址。", 400)
        if not urllib.parse.urlsplit(url).scheme.lower().startswith("http"):
            raise ImportServiceError("RSS 只支持 http/https。", 400)
        source_url = url
        simulate_error = _text(payload.get("simulate_error"))
        if simulate_error:
            return self._store_record(
                {
                    "import_id": self._safe_import_id(),
                    "status": "failed",
                    "source": source_url,
                    "kind": "rss",
                    "error": f"RSS 解析失败：{simulate_error}",
                    "retryable": True,
                    "preview": {},
                    "created_at": _now(),
                }
            )
        supplied = _text(payload.get("body"))
        if supplied:
            raw = supplied
        else:
            _title, _source, raw = self._fetch_url(source_url)
        try:
            root = ET.fromstring(raw)
        except ET.ParseError as exc:
            return self._store_record(
                {
                    "import_id": self._safe_import_id(),
                    "status": "failed",
                    "source": source_url,
                    "kind": "rss",
                    "error": f"RSS 解析失败：{exc}",
                    "retryable": True,
                    "preview": {},
                    "created_at": _now(),
                }
            )
        items = root.findall(".//item")
        articles = []
        for item in items:
            title = _text(item.findtext("title"))
            body = _text(item.findtext("description"))
            if not body:
                body = _text(item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded"))
            if not title or not body:
                continue
            articles.append(
                {
                    "article_index": len(articles),
                    "title": title,
                    "source": root.findtext(".//channel/title") or source_url,
                    "body": _strip_tags(body),
                    "duplicate": bool(self._duplicate_entry(library, body, title)),
                }
            )
        if not articles:
            return self._store_record(
                {
                    "import_id": self._safe_import_id(),
                    "status": "failed",
                    "source": source_url,
                    "kind": "rss",
                    "error": "RSS 没有可导入的条目。",
                    "retryable": True,
                    "preview": {},
                    "created_at": _now(),
                }
            )
        for row in articles:
            row["word_count"] = _word_count(row["body"])
            row["estimated_model_cost"] = _estimate_cost(
                row["body"], row["title"], row["source"], self._estimator
            )
        return self._store_record(
            {
                "import_id": self._safe_import_id(),
                "status": "preview",
                "source": source_url,
                "kind": "rss",
                "error": "",
                "retryable": True,
                "preview": {
                    "articles": articles,
                    "duplicate_count": sum(1 for row in articles if row["duplicate"]),
                    "estimated_model_cost": round(
                        sum(row["estimated_model_cost"] for row in articles),
                        8,
                    ),
                    "staged": False,
                },
                "created_at": _now(),
            }
        )

    def retry(self, import_id: Any) -> dict:
        record = self._read_record(import_id)
        record["retried_at"] = _now()
        record["retry_count"] = int(record.get("retry_count") or 0) + 1
        return self._store_record(record)
