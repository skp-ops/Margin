#!/usr/bin/env python3
"""Extract magazine articles from downloaded EPUB issues."""

from __future__ import annotations

import argparse
import html
import json
import posixpath
import re
import shutil
import sys
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable, Iterator, Optional


VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}

BLOCK_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "li"}

IGNORED_CLASS_PARTS = {
    "navbar",
    "link_navbar",
    "recirc",
    "related",
    "newsletter-prompt",
}

IGNORED_TEST_IDS = {
    "GenericCallout",
    "PaywallInlineBarrierWrapper",
    "visual-story-carousel",
    "carousel-container",
}

BOILERPLATE_PREFIXES = (
    "this article was downloaded by",
    "this poem appears in the",
    "let us know what you think about this article",
    "you’re reading the ",
    "you're reading the ",
    "sign up to receive it in your inbox",
    "read an interview with the author",
    "e-mail your questions",
    "listen to ",
    "helen, help me!",
    "what we’re reading",
    "what we're reading",
    "discover notable new fiction",
    "jump to:",
    "read in spanish | leer en español",
    "what say you?",
    "lead illustration sources:",
    "illustration by ",
    "this article was featured in",
    "sign up for our newsletter",
)

PUBLICATION_NAMES = {
    "01_economist": "The_Economist",
    "02_new_yorker": "The_New_Yorker",
    "04_atlantic": "The_Atlantic",
    "05_wired": "Wired",
}

NON_ARTICLE_TITLES = {
    "the weekly cartoon",
    "the new yorker festival",
    "cover",
    "table of contents",
    "contents",
    "masthead",
}

NON_ARTICLE_TITLE_PREFIXES = (
    "cartoon:",
    "cartoon ",
    "quiz:",
    "p.s. good stuff on the internet",
    "p.s. good stuff on the internet:",
)

SOURCE_PRIORS = {
    "01_economist": {"政治": 1.5, "经济": 1.7, "人文": 0.5},
    "02_new_yorker": {"人文": 1.8, "社会": 0.8},
    "04_atlantic": {"政治": 0.5, "社会": 1.2, "人文": 0.8},
    "05_wired": {"科技": 3.0, "政治": 0.8, "经济": 0.5},
}

SECTION_TAGS = {
    "science & technology": "科技",
    "science and technology": "科技",
    "technology": "科技",
    "business": "经济",
    "finance & economics": "经济",
    "finance and economics": "经济",
    "finance": "经济",
    "economic": "经济",
    "politics": "政治",
    "the political scene": "政治",
    "united states": "政治",
    "international": "政治",
    "leaders": "政治",
    "asia": "政治",
    "china": "政治",
    "europe": "政治",
    "britain": "政治",
    "americas": "政治",
    "middle east & africa": "政治",
    "middle east and africa": "政治",
    "comment": "政治",
    "the talk of the town": "社会",
    "reporting & essays": "社会",
    "reporting and essays": "社会",
    "takes": "人文",
    "the critics": "人文",
    "books & arts": "人文",
    "books and arts": "人文",
    "culture": "人文",
    "fiction": "人文",
    "poems": "人文",
    "poetry": "人文",
    "the theatre": "人文",
    "theater": "人文",
    "the art world": "人文",
    "shouts & murmurs": "人文",
    "goings on": "人文",
    "briefly noted": "人文",
    "health": "健康",
    "science": "科学",
    "education": "教育",
    "family": "社会",
    "ideas": "人文",
    "gear": "科技",
    "security": "科技",
    "the big story": "科技",
    "food scene": "生活",
    "tables for two": "生活",
    "on and off the avenue": "生活",
}


KEYWORDS: dict[str, set[str]] = {
    "科技": {
        "ai",
        "algorithm",
        "app",
        "artificial intelligence",
        "browser",
        "chip",
        "cloud",
        "computer",
        "cybersecurity",
        "data",
        "digital",
        "device",
        "encryption",
        "google",
        "hacker",
        "internet",
        "iphone",
        "microsoft",
        "online",
        "openai",
        "platform",
        "robot",
        "semiconductor",
        "silicon valley",
        "smartphone",
        "social media",
        "software",
        "startup",
        "surveillance",
        "tech",
        "technology",
        "tiktok",
        "twitter",
        "x corp",
    },
    "政治": {
        "administration",
        "campaign",
        "congress",
        "constitution",
        "democrat",
        "diplomacy",
        "election",
        "foreign policy",
        "government",
        "governor",
        "immigration",
        "lawmaker",
        "mayor",
        "military",
        "minister",
        "nato",
        "parliament",
        "policy",
        "political",
        "politics",
        "president",
        "republican",
        "sanction",
        "senate",
        "senator",
        "state department",
        "trump",
        "vote",
        "voter",
        "war",
    },
    "经济": {
        "bank",
        "bond",
        "business",
        "capitalism",
        "company",
        "corporate",
        "debt",
        "economy",
        "economic",
        "employment",
        "finance",
        "financial",
        "gdp",
        "inflation",
        "interest rate",
        "investment",
        "investor",
        "market",
        "manufacturing",
        "price",
        "profit",
        "revenue",
        "stock",
        "tariff",
        "tax",
        "trade",
        "unemployment",
        "wage",
        "wealth",
    },
    "社会": {
        "abortion",
        "community",
        "crime",
        "criminal justice",
        "discrimination",
        "education",
        "family",
        "gender",
        "housing",
        "hunger",
        "immigrant",
        "inequality",
        "labor",
        "labour",
        "police",
        "poverty",
        "race",
        "religion",
        "school",
        "society",
        "social",
        "university",
        "welfare",
        "workplace",
    },
    "人文": {
        "album",
        "art",
        "artist",
        "author",
        "book",
        "cinema",
        "culture",
        "dance",
        "exhibition",
        "fiction",
        "film",
        "history",
        "literary",
        "literature",
        "museum",
        "music",
        "musician",
        "novel",
        "novelist",
        "painting",
        "photographer",
        "photography",
        "play",
        "poem",
        "poetry",
        "theater",
        "theatre",
        "writer",
    },
    "健康": {
        "cancer",
        "disease",
        "doctor",
        "drug",
        "health",
        "hospital",
        "jet lag",
        "medical",
        "medicine",
        "mental health",
        "obesity",
        "patient",
        "public health",
        "vaccine",
        "virus",
    },
    "科学": {
        "archaeology",
        "biology",
        "evolution",
        "fossil",
        "nasa",
        "physics",
        "research",
        "science",
        "scientific",
        "scientist",
        "space",
        "species",
        "study",
        "telescope",
    },
    "环境": {
        "biodiversity",
        "carbon",
        "climate",
        "conservation",
        "emission",
        "energy",
        "environment",
        "fossil fuel",
        "greenhouse",
        "pollution",
        "renewable",
        "sustainability",
    },
    "教育": {
        "admission",
        "classroom",
        "college",
        "curriculum",
        "education",
        "school",
        "student",
        "teacher",
        "university",
    },
    "体育": {
        "baseball",
        "basketball",
        "championship",
        "coach",
        "football",
        "golf",
        "marathon",
        "nfl",
        "olympic",
        "player",
        "runner",
        "running",
        "soccer",
        "sport",
        "tennis",
        "tournament",
    },
    "法律": {
        "attorney",
        "constitution",
        "court",
        "judge",
        "law",
        "lawsuit",
        "lawyer",
        "legal",
        "precedent",
        "rights",
        "supreme court",
        "trial",
    },
}

PHRASE_WEIGHT = {
    "科技": 1.35,
    "政治": 1.2,
    "经济": 1.15,
    "社会": 1.0,
    "人文": 1.0,
    "健康": 1.25,
    "科学": 1.15,
    "环境": 1.2,
    "教育": 1.1,
    "体育": 1.2,
    "法律": 1.1,
}


@dataclass
class Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[object] = field(default_factory=list)
    parent: Optional["Node"] = None

    def classes(self) -> set[str]:
        value = self.attrs.get("class", "")
        return {part.lower() for part in value.split() if part}


class DomParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("document")
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        node = Node(
            tag,
            {key.lower(): (value or "") for key, value in attrs},
            parent=self.stack[-1],
        )
        self.stack[-1].children.append(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, Optional[str]]]
    ) -> None:
        tag = tag.lower()
        node = Node(
            tag,
            {key.lower(): (value or "") for key, value in attrs},
            parent=self.stack[-1],
        )
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        if data:
            self.stack[-1].children.append(data)


def parse_html(payload: bytes) -> Node:
    parser = DomParser()
    parser.feed(payload.decode("utf-8", errors="replace"))
    parser.close()
    return parser.root


def walk(node: Node) -> Iterator[Node]:
    yield node
    for child in node.children:
        if isinstance(child, Node):
            yield from walk(child)


def node_text(node: Node, preserve_breaks: bool = True) -> str:
    pieces: list[str] = []

    def visit(item: object) -> None:
        if isinstance(item, str):
            pieces.append(item)
            return
        assert isinstance(item, Node)
        if item.tag == "br":
            pieces.append("\n" if preserve_breaks else " ")
            return
        if item.tag in {"script", "style", "svg"}:
            return
        for child in item.children:
            visit(child)

    visit(node)
    return clean_text("".join(pieces), preserve_breaks=preserve_breaks)


def clean_text(text: str, preserve_breaks: bool = True) -> str:
    text = html.unescape(text).replace("\xa0", " ").replace("\u00ad", "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if preserve_breaks:
        lines = [re.sub(r"[ \t\f\v]+", " ", line).strip() for line in text.split("\n")]
        cleaned = "\n".join(lines)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
        return cleaned.strip()
    return re.sub(r"\s+", " ", text).strip()


def strip_markup(text: str) -> str:
    return re.sub(r"</?[A-Za-z][^>]{0,240}>", "", text)


def clean_title(text: str) -> str:
    cleaned = clean_text(text, False)
    cleaned = strip_markup(html.unescape(cleaned))
    return clean_text(cleaned, False).strip(" \t,;:")


def is_ignored(node: Node) -> bool:
    current: Optional[Node] = node
    while current is not None and current.tag != "document":
        classes = current.classes()
        if any(
            ignored in class_name
            for class_name in classes
            for ignored in IGNORED_CLASS_PARTS
        ):
            return True
        if current.attrs.get("aria-hidden", "").lower() == "true":
            return True
        if current.attrs.get("role", "").lower() == "presentation":
            return True
        if current.attrs.get("data-testid") in IGNORED_TEST_IDS:
            return True
        current = current.parent
    return False


def first_matching(node: Node, predicate) -> Optional[Node]:
    for candidate in walk(node):
        if candidate is not node and predicate(candidate):
            return candidate
    return None


def nodes_matching(node: Node, predicate) -> list[Node]:
    return [
        candidate
        for candidate in walk(node)
        if candidate is not node and predicate(candidate)
    ]


def attr_or_empty(node: Node, name: str) -> str:
    return node.attrs.get(name, "")


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def read_container_root(zf: zipfile.ZipFile) -> str:
    root = ET.fromstring(zf.read("META-INF/container.xml"))
    for item in root.iter():
        if local_name(item.tag) == "rootfile":
            path = item.attrib.get("full-path")
            if path:
                return path
    raise ValueError("EPUB has no OPF rootfile")


@dataclass
class SpineItem:
    href: str
    media_type: str


@dataclass
class TocEntry:
    title: str
    href: str
    parent_title: str = ""
    depth: int = 0


def read_package(zf: zipfile.ZipFile) -> tuple[str, str, list[SpineItem], list[TocEntry]]:
    opf_path = read_container_root(zf)
    base_dir = posixpath.dirname(opf_path)
    root = ET.fromstring(zf.read(opf_path))

    title = ""
    manifest: dict[str, tuple[str, str]] = {}
    spine_ids: list[str] = []
    toc_id = ""

    for element in root.iter():
        name = local_name(element.tag)
        if name == "title" and not title:
            title = clean_text(element.text or "", False)
        elif name == "item":
            item_id = element.attrib.get("id", "")
            href = element.attrib.get("href", "")
            media_type = element.attrib.get("media-type", "")
            if item_id and href:
                manifest[item_id] = (href, media_type)
            if "nav" in element.attrib.get("properties", "").split():
                toc_id = item_id
        elif name == "spine":
            toc_id = element.attrib.get("toc", toc_id)
        elif name == "itemref":
            item_id = element.attrib.get("idref", "")
            if item_id:
                spine_ids.append(item_id)

    spine: list[SpineItem] = []
    for item_id in spine_ids:
        if item_id not in manifest:
            continue
        href, media_type = manifest[item_id]
        if media_type not in {
            "application/xhtml+xml",
            "text/html",
            "application/x-dtbook+xml",
        }:
            continue
        full_href = posixpath.normpath(posixpath.join(base_dir, href))
        spine.append(SpineItem(full_href, media_type))

    toc_entries: list[TocEntry] = []
    if toc_id and toc_id in manifest:
        ncx_href, ncx_type = manifest[toc_id]
        if "ncx" in ncx_type or ncx_href.lower().endswith(".ncx"):
            ncx_path = posixpath.normpath(posixpath.join(base_dir, ncx_href))
            toc_entries = read_ncx(zf, ncx_path)

    return title, opf_path, spine, toc_entries


def read_ncx(zf: zipfile.ZipFile, ncx_path: str) -> list[TocEntry]:
    try:
        root = ET.fromstring(zf.read(ncx_path))
    except (KeyError, ET.ParseError):
        return []

    entries: list[TocEntry] = []
    ncx_dir = posixpath.dirname(ncx_path)

    def visit(node: ET.Element, ancestors: list[str], depth: int) -> None:
        for child in node:
            if local_name(child.tag) != "navPoint":
                continue
            title = ""
            src = ""
            for part in child:
                part_name = local_name(part.tag)
                if part_name == "navLabel":
                    for text_node in part.iter():
                        if local_name(text_node.tag) == "text" and text_node.text:
                            title = clean_title(text_node.text)
                            break
                elif part_name == "content":
                    src = part.attrib.get("src", "")
            next_ancestors = ancestors
            if title and src:
                href = posixpath.normpath(
                    posixpath.join(ncx_dir, src.split("#", 1)[0])
                )
                parent_title = ancestors[-1] if ancestors else ""
                entries.append(TocEntry(title, href, parent_title, depth))
                next_ancestors = ancestors + [title]
            visit(child, next_ancestors, depth + 1)

    for child in root:
        if local_name(child.tag) == "navMap":
            visit(child, [], 0)
    return entries


def toc_maps(
    issue_title: str, entries: list[TocEntry]
) -> tuple[dict[str, TocEntry], dict[str, str]]:
    best: dict[str, TocEntry] = {}
    for entry in entries:
        if entry.title == issue_title:
            continue
        current = best.get(entry.href)
        if current is None or (
            entry.depth,
            len(entry.title),
        ) > (
            current.depth,
            len(current.title),
        ):
            best[entry.href] = entry
    parents = {
        entry.href: entry.parent_title
        for entry in entries
        if entry.parent_title and entry.parent_title != issue_title
    }
    return best, parents


def is_boilerplate(text: str) -> bool:
    lowered = text.casefold().strip()
    if not lowered:
        return True
    if re.fullmatch(
        r"(?:this article appears in .*?\.\s*)?subscribe now\.?", lowered
    ):
        return True
    if (
        len(lowered) < 300
        and lowered.endswith("subscribe now.")
        and (
            "this article appears" in lowered
            or "this article will appear" in lowered
            or "a version of this article" in lowered
        )
    ):
        return True
    if "article appears in the " in lowered and "print edition" in lowered:
        return True
    if "we receive a commission" in lowered and len(lowered) < 500:
        return True
    if lowered.lstrip("* ").startswith("lead illustration sources:"):
        return True
    if "photograph by " in lowered and len(lowered) < 400:
        return True
    if (
        "let us know what you think about this article" in lowered
        and len(lowered) < 700
    ):
        return True
    if lowered.startswith(BOILERPLATE_PREFIXES):
        return True
    if lowered.startswith("http://") or lowered.startswith("https://"):
        return True
    if re.fullmatch(r"[\W_]+", lowered):
        return True
    return False


@dataclass
class Block:
    kind: str
    text: str
    node: Node


def collect_blocks(root: Node) -> list[Block]:
    blocks: list[Block] = []

    def visit(node: Node) -> None:
        if node.tag != "hr" and is_ignored(node):
            return
        if node.tag == "hr":
            blocks.append(Block("hr", "", node))
            return
        if node.tag in BLOCK_TAGS:
            preserve = node.tag not in {"h1", "h2", "h3", "h4", "h5", "h6"}
            raw_text = node_text(node, preserve_breaks=preserve)
            text = (
                clean_title(raw_text)
                if node.tag in {"h1", "h2", "h3", "h4", "h5", "h6"}
                else strip_markup(raw_text)
            )
            if text and not is_boilerplate(text):
                blocks.append(Block(node.tag, text, node))
                return
        for child in node.children:
            if isinstance(child, Node):
                visit(child)

    visit(root)
    return blocks


def node_by_id(root: Node, target_id: str) -> Optional[Node]:
    return first_matching(root, lambda node: node.attrs.get("id") == target_id)


def node_by_test_id(root: Node, test_id: str) -> list[Node]:
    return nodes_matching(
        root, lambda node: node.attrs.get("data-testid") == test_id
    )


def first_h1_text(root: Node) -> str:
    node = first_matching(root, lambda candidate: candidate.tag == "h1")
    return clean_title(node_text(node, False)) if node else ""


def find_section_text(root: Node, source: str) -> str:
    if source == "01_economist":
        node = first_matching(
            root,
            lambda item: "te_section_title" in item.classes()
            and item.tag in {"span", "p", "div"},
        )
        return node_text(node, False) if node else ""

    if source == "02_new_yorker":
        for node in nodes_matching(root, lambda item: item.tag == "p"):
            if node.classes() == {"calibre_2"}:
                links = nodes_matching(node, lambda item: item.tag == "a")
                if len(links) == 1:
                    href = links[0].attrs.get("href", "")
                    if "newyorker.com/magazine/" in href:
                        candidate = node_text(node, False)
                        if 0 < len(candidate) <= 80:
                            return candidate
        return ""

    if source == "05_wired":
        rubric = first_matching(
            root, lambda item: item.attrs.get("data-testid") == "ContentHeaderRubric"
        )
        if rubric:
            links = nodes_matching(rubric, lambda item: item.tag == "a")
            for link in links:
                href = link.attrs.get("href", "")
                if "/author/" in href:
                    continue
                if "/category/" not in href:
                    continue
                text = node_text(link, False)
                if text and len(text) <= 80:
                    return text

    return ""


def clean_blocks(blocks: Iterable[Block]) -> list[Block]:
    result: list[Block] = []
    for block in blocks:
        if block.kind == "hr":
            if result and result[-1].kind != "hr":
                result.append(block)
            continue
        if is_boilerplate(block.text):
            continue
        if block.text.casefold().startswith("podcast:"):
            continue
        if block.text.casefold() == "helen, help me!":
            continue
        result.append(block)
    while result and result[-1].kind == "hr":
        result.pop()
    return result


def split_on_hr(blocks: list[Block]) -> list[list[Block]]:
    groups: list[list[Block]] = [[]]
    for block in blocks:
        if block.kind == "hr":
            if groups[-1]:
                groups.append([])
        else:
            groups[-1].append(block)
    return [group for group in groups if group]


def short_heading(block: Block) -> bool:
    if block.kind == "hr" or len(block.text) > 90:
        return False
    return "\n" not in block.text


def infer_roundup_title(group: list[Block], fallback: str) -> str:
    heading_candidates: list[str] = []
    for block in group[:5]:
        text = block.text.strip()
        if block.kind == "hr" or not short_heading(block):
            continue
        if text.casefold().startswith("by "):
            continue
        heading_candidates.append(text)
    if not heading_candidates:
        if group:
            quoted = re.findall(r"[“\"]([^”\"]{2,100})[”\"]", group[0].text)
            if quoted:
                return clean_title(quoted[0])
        return fallback

    first = heading_candidates[0]
    if first.casefold() in {"about town", "out there", "on the horizon"}:
        if len(heading_candidates) > 1:
            return f"{first}: {heading_candidates[1]}"
    return first


def leading_bold_text(block: Block) -> str:
    for node in walk(block.node):
        if node.tag != "span":
            continue
        classes = " ".join(node.classes())
        if "bold" not in classes:
            continue
        text = node_text(node, False)
        if text and len(text) <= 180:
            return text
    return ""


def strip_roundup_headings(group: list[Block], title: str) -> list[Block]:
    title_parts = {
        part.strip().casefold()
        for part in re.split(r":", title)
        if part.strip()
    }
    start = 0
    while start < len(group):
        block = group[start]
        if not short_heading(block) or block.text.casefold() not in title_parts:
            break
        start += 1
    return clean_blocks(group[start:] if start < len(group) else group)


def block_word_count(blocks: list[Block]) -> int:
    return len(
        re.findall(
            r"[\w’'-]+",
            "\n".join(block.text for block in blocks if block.kind != "hr"),
            flags=re.UNICODE,
        )
    )


@dataclass
class ExtractedArticle:
    title: str
    section: str
    blocks: list[Block]
    source_href: str


def extract_economist(root: Node, toc_title: str, toc_section: str) -> list[ExtractedArticle]:
    title = first_h1_text(root) or toc_title
    if title.casefold().strip() in NON_ARTICLE_TITLES or title.casefold().startswith(
        NON_ARTICLE_TITLE_PREFIXES
    ):
        return []
    section = find_section_text(root, "01_economist") or toc_section
    body_root = first_matching(root, lambda node: node.tag == "body") or root
    blocks = clean_blocks(collect_blocks(body_root))
    filtered: list[Block] = []
    for block in blocks:
        if block.kind == "h1" and node_text(block.node, False) == title:
            continue
        if (
            not filtered
            and section
            and block.text.casefold().startswith(section.casefold() + " |")
        ):
            continue
        if block.kind == "h3" and re.search(
            r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\b",
            block.text,
        ):
            continue
        if section and block.text == section and len(block.text) < 120:
            continue
        filtered.append(block)
    if not title or block_word_count(filtered) < 20:
        return []
    return [ExtractedArticle(title, section, filtered, "")]


def extract_new_yorker(
    root: Node, toc_title: str, toc_section: str, href: str
) -> list[ExtractedArticle]:
    if toc_title.casefold().strip() in NON_ARTICLE_TITLES or toc_title.casefold().startswith(
        NON_ARTICLE_TITLE_PREFIXES
    ):
        return []
    section = find_section_text(root, "02_new_yorker") or toc_section
    body_root = first_matching(root, lambda node: node.tag == "body") or root
    all_blocks = clean_blocks(collect_blocks(body_root))

    # The New Yorker uses paragraph class calibre_2 for bylines, photo credits,
    # newsletter prompts and other furniture. Article prose uses calibre_3.
    body_blocks = [
        block
        for block in all_blocks
        if block.kind in {"h2", "h3", "h4", "h5", "h6", "hr"}
        or (
            block.kind in {"p", "blockquote", "li"}
            and "calibre_2" not in block.node.classes()
        )
    ]

    # Book-review round-ups contain one complete review per paragraph, each
    # beginning with a bold book title. Split those instead of merging them.
    if toc_title.casefold() == "briefly noted":
        reviews: list[list[Block]] = []
        for block in body_blocks:
            if is_boilerplate(block.text):
                continue
            if block.kind == "p" and leading_bold_text(block) and block_word_count([block]) > 35:
                reviews.append([block])
            elif reviews:
                reviews[-1].append(block)
        reviews = [
            clean_blocks(group)
            for group in reviews
            if block_word_count(clean_blocks(group)) >= 25
        ]
        if reviews:
            return [
                ExtractedArticle(
                    leading_bold_text(group[0]) or f"Briefly Noted {index + 1}",
                    section or "The Critics",
                    group,
                    href,
                )
                for index, group in enumerate(reviews)
            ]

    groups = split_on_hr(body_blocks)
    if len(groups) <= 1:
        if not toc_title or block_word_count(body_blocks) < 20:
            return []
        return [ExtractedArticle(toc_title, section, body_blocks, href)]

    articles: list[ExtractedArticle] = []
    for index, group in enumerate(groups):
        minimum_words = 60 if section.casefold() == "goings on" else 15
        if block_word_count(group) < minimum_words:
            continue
        title = toc_title if index == 0 and toc_title else infer_roundup_title(group, toc_title)
        if not title:
            title = f"{section or 'Article'} {index + 1}"
        if title.casefold().startswith(NON_ARTICLE_TITLE_PREFIXES):
            continue
        if section.casefold() == "goings on":
            group = strip_roundup_headings(group, title)
        articles.append(ExtractedArticle(title, section, group, href))
    return articles


def extract_atlantic(root: Node, toc_title: str, toc_section: str) -> list[ExtractedArticle]:
    title = first_h1_text(root) or toc_title
    if title.casefold().strip() in NON_ARTICLE_TITLES or title.casefold().startswith(
        NON_ARTICLE_TITLE_PREFIXES
    ):
        return []
    body_root = (
        node_by_id(root, "from-json-by-calibre")
        or first_matching(root, lambda node: node.tag == "body")
        or root
    )
    blocks = clean_blocks(collect_blocks(body_root))
    filtered: list[Block] = []
    for block in blocks:
        if block.kind == "h1" and node_text(block.node, False) == title:
            continue
        lowered = block.text.casefold()
        if lowered.startswith("this article was downloaded by calibre"):
            continue
        filtered.append(block)
    if not title or block_word_count(filtered) < 20:
        return []
    return [ExtractedArticle(title, toc_section, filtered, "")]


def extract_wired(root: Node, toc_title: str, toc_section: str) -> list[ExtractedArticle]:
    title = first_h1_text(root) or toc_title
    if title.casefold().strip() in NON_ARTICLE_TITLES or title.casefold().startswith(
        NON_ARTICLE_TITLE_PREFIXES
    ):
        return []
    section = find_section_text(root, "05_wired") or toc_section
    wrappers = node_by_test_id(root, "BodyWrapper")
    if not wrappers:
        wrappers = [first_matching(root, lambda node: node.tag == "body") or root]

    blocks: list[Block] = []
    for wrapper in wrappers:
        blocks.extend(collect_blocks(wrapper))
    blocks = clean_blocks(blocks)

    filtered: list[Block] = []
    for block in blocks:
        lowered = block.text.casefold()
        if block.kind == "h1" and lowered == title.casefold():
            continue
        if lowered.startswith("let us know what you think about this article"):
            continue
        if "mail@wired.com" in lowered and len(lowered) < 180:
            continue
        filtered.append(block)
    if not title or block_word_count(filtered) < 20:
        return []
    return [ExtractedArticle(title, section, filtered, "")]


def word_pattern(word: str) -> re.Pattern[str]:
    escaped = re.escape(word)
    return re.compile(rf"(?<![A-Za-z]){escaped}(?![A-Za-z])", re.IGNORECASE)

KEYWORD_PATTERNS = {
    category: [(word, word_pattern(word)) for word in words]
    for category, words in KEYWORDS.items()
}


def classify_article(source: str, title: str, section: str, body: str) -> str:
    title_sample = title.casefold()
    section_sample = section.casefold().strip()
    body_sample = body.casefold()[:18000]
    scores = Counter(SOURCE_PRIORS.get(source, {}))

    section_tag = SECTION_TAGS.get(section_sample)
    if section_tag:
        scores[section_tag] += 8

    for category, patterns in KEYWORD_PATTERNS.items():
        title_hits = sum(len(pattern.findall(title_sample)) for _, pattern in patterns)
        body_hits = sum(len(pattern.findall(body_sample)) for _, pattern in patterns)
        score = min(title_hits, 5) * 2.4 + min(body_hits, 35) * PHRASE_WEIGHT[category]
        scores[category] += score

    title_overrides = (
        (r"\bmarathon\b|\bworkout\b|\bwork out\b", "体育", 12),
        (r"\bjet lag\b|\binsomnia\b", "健康", 12),
        (r"\beconomics of\b", "经济", 6),
        (r"^letters to the editor$", "社会", 12),
    )
    for pattern, tag, boost in title_overrides:
        if re.search(pattern, title_sample, re.IGNORECASE):
            scores[tag] += boost

    if not any(scores[category] > 0 for category in KEYWORDS):
        return section_tag or "人文"

    priority = {
        "科技": 0,
        "政治": 1,
        "经济": 2,
        "健康": 3,
        "环境": 4,
        "科学": 5,
        "法律": 6,
        "教育": 7,
        "体育": 8,
        "社会": 9,
        "人文": 10,
    }
    return max(scores, key=lambda item: (scores[item], -priority.get(item, 99)))


def slugify(value: str, max_length: int = 80) -> str:
    normalized = unicodedata.normalize("NFKD", html.unescape(value))
    ascii_value = normalized.encode("ascii", "ignore").decode("ascii")
    ascii_value = ascii_value.replace("&", " and ")
    ascii_value = re.sub(r"[^A-Za-z0-9]+", "-", ascii_value).strip("-").lower()
    if not ascii_value:
        ascii_value = "article"
    return ascii_value[:max_length].rstrip("-")


def blocks_to_markdown(blocks: list[Block]) -> str:
    lines: list[str] = []
    for block in blocks:
        if block.kind == "hr":
            lines.append("---")
            continue
        text = block.text.strip()
        if not text:
            continue
        if block.kind in {"h2", "h3", "h4", "h5", "h6"}:
            lines.append(f"## {text}")
        elif block.kind == "blockquote":
            rendered = "\n".join(f"> {line}" for line in text.splitlines())
            lines.append(rendered)
        elif block.kind == "li":
            lines.append(f"- {text}")
        else:
            lines.append(text)
    return "\n\n".join(lines).strip()


def issue_date_from_path(path: Path) -> str:
    match = re.search(r"(2026)\.(\d{2})\.(\d{2})", str(path))
    if not match:
        raise ValueError(f"Cannot determine issue date: {path}")
    return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"


def extract_issue(epub_path: Path, output_root: Path) -> dict[str, object]:
    relative = epub_path.relative_to(epub_path.parents[2])
    source = relative.parts[0]
    publication = PUBLICATION_NAMES[source]
    issue_date = issue_date_from_path(epub_path)
    destination = output_root / publication / issue_date
    destination.mkdir(parents=True, exist_ok=True)

    articles_added = 0
    skipped: list[str] = []
    tag_counts: Counter[str] = Counter()

    with zipfile.ZipFile(epub_path) as zf:
        issue_title, _, spine, toc_entries = read_package(zf)
        toc_by_href, sections_by_href = toc_maps(issue_title, toc_entries)
        seen_articles: set[tuple[str, str]] = set()

        for item in spine:
            href = item.href
            if source == "01_economist" and posixpath.basename(href) in {
                "cover.xhtml",
                "book_toc.html",
                "ad_page.html.html",
            }:
                continue
            toc_entry = toc_by_href.get(href)
            toc_title = toc_entry.title if toc_entry else ""
            toc_section = sections_by_href.get(href, "")

            if source == "04_atlantic" or source == "05_wired":
                if not re.search(r"/article_\d+/", href):
                    continue

            try:
                root = parse_html(zf.read(href))
            except KeyError:
                skipped.append(f"{href}: missing from EPUB")
                continue

            if source == "01_economist":
                extracted = extract_economist(root, toc_title, toc_section)
            elif source == "02_new_yorker":
                extracted = extract_new_yorker(root, toc_title, toc_section, href)
            elif source == "04_atlantic":
                extracted = extract_atlantic(root, toc_title, toc_section)
            elif source == "05_wired":
                extracted = extract_wired(root, toc_title, toc_section)
            else:
                extracted = []

            for article in extracted:
                body = blocks_to_markdown(article.blocks)
                if len(body) < 140:
                    skipped.append(f"{href}: {article.title[:70]} (too short)")
                    continue
                key = (article.title.casefold(), body[:1000])
                if key in seen_articles:
                    skipped.append(f"{href}: duplicate content")
                    continue
                seen_articles.add(key)

                tag = classify_article(source, article.title, article.section, body)
                articles_added += 1
                tag_counts[tag] += 1
                filename = f"{articles_added:03d}_{slugify(article.title)}.md"
                output = (
                    "---\n"
                    f"tag: {tag}\n"
                    "---\n\n"
                    f"# {article.title}\n\n"
                    f"{body}\n"
                )
                (destination / filename).write_text(output, encoding="utf-8")

    return {
        "epub": str(epub_path),
        "publication": publication,
        "issue_date": issue_date,
        "articles": articles_added,
        "tags": dict(tag_counts),
        "skipped": skipped,
    }


def discover_epubs(repo: Path, year: str = "") -> list[Path]:
    year_pattern = re.compile(rf"{re.escape(year)}[._-]") if year else None
    return sorted(
        path
        for path in repo.glob("**/*.epub")
        if path.parts and (year_pattern is None or year_pattern.search(path.name))
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--repo",
        type=Path,
        default=Path(__file__).with_name("awesome-english-ebooks"),
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).with_name("data") / "studies" / "imported",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=Path(__file__).with_name("data") / "imports" / "import_report.json",
    )
    parser.add_argument("--year", default="", help="只处理文件名包含指定年份的 EPUB。")
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()

    repo = args.repo.resolve()
    out = args.out.resolve()
    epubs = discover_epubs(repo, args.year)
    if not epubs:
        print(f"No matching EPUBs found under {repo}", file=sys.stderr)
        return 2

    if out.exists():
        if not args.overwrite:
            print(f"Output already exists: {out}. Use --overwrite to replace it.", file=sys.stderr)
            return 2
        shutil.rmtree(out)
    out.mkdir(parents=True)

    results: list[dict[str, object]] = []
    publication_totals: Counter[str] = Counter()
    all_tag_totals: Counter[str] = Counter()

    for index, epub in enumerate(epubs, 1):
        try:
            result = extract_issue(epub, out)
        except Exception as exc:
            print(f"[{index:03d}/{len(epubs):03d}] FAILED {epub}: {exc}", file=sys.stderr)
            results.append({"epub": str(epub), "error": repr(exc)})
            continue
        results.append(result)
        publication_totals[str(result["publication"])] += int(result["articles"])
        all_tag_totals.update(result["tags"])
        print(
            f"[{index:03d}/{len(epubs):03d}] "
            f"{result['publication']} {result['issue_date']}: "
            f"{result['articles']} articles"
        )

    report = {
        "source_repository": "https://github.com/hehonghui/awesome-english-ebooks",
        "epub_count": len(epubs),
        "article_count": sum(publication_totals.values()),
        "publication_totals": dict(publication_totals),
        "tag_totals": dict(all_tag_totals),
        "issues": results,
    }
    report_path = args.report.resolve()
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({k: report[k] for k in report if k != "issues"}, ensure_ascii=False, indent=2))
    return 0 if len(results) == len(epubs) and all("error" not in item for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
