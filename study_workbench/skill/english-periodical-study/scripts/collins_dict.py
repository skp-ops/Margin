#!/usr/bin/env python3
"""
Pure-Python Collins MDX dictionary parser & SQLite cache builder.
Supports MDict 2.0 (Encrypted="2", UTF-8, zlib) without external mdx libraries.
"""

import json
import re
import sqlite3
import struct
import zlib
from html.parser import HTMLParser
from pathlib import Path
from typing import Optional


_EXACT_GRAMMAR_MAP = {
    "usu ADJ n": "通常作定语修饰名词",
    "ADJ n": "作定语修饰名词",
    "oft ADJ n": "常作定语修饰名词",
    "v-link ADJ": "常接系动词后作表语",
    "V": "可作不及物动词",
    "V n": "接名词宾语",
    "Also V n": "也可接名词宾语",
    "be V-ed": "常用被动语态",
    "oft be V-ed": "常用于被动语态",
    "V-ed": "常用过去分词/被动形式",
    "V-ing": "常用现在分词形式",
    "V to-inf": "后接不定式 to do",
    "V -ing": "后接动名词 -ing",
    "V that": "后接 that 从句",
    "V wh": "后接疑问词从句",
    "V n to-inf": "接宾语 + 不定式 to do",
    "V n -ing": "接宾语 + 动名词 -ing",
    "V n into -ing": "接宾语 + into doing",
    "N-COUNT": "可数名词",
    "N-UNCOUNT": "不可数名词",
    "N-PLURAL": "常用复数",
    "N-SING": "常用单数",
}


def _explain_grammar_code(code: str) -> str:
    c = re.sub(r"\s+", " ", code).strip()
    if not c:
        return ""
    if c in _EXACT_GRAMMAR_MAP:
        return _EXACT_GRAMMAR_MAP[c]

    # Match V <prep> n patterns, e.g. "V at n", "V over n", "Also V on n"
    m = re.match(r"^(Also\s+|usu\s+|oft\s+)?V\s+([a-z/]+)\s+n$", c)
    if m:
        prefix = m.group(1) or ""
        prep = m.group(2)
        p_cn = "也可" if "Also" in prefix else ("通常" if "usu" in prefix else ("常" if "oft" in prefix else ""))
        return f"{p_cn}接介词 {prep} + 名词"

    # Generic compositional fallback
    parts = []
    if c.startswith("Also "):
        parts.append("也可")
        c_rest = c[5:]
    elif c.startswith("usu "):
        parts.append("通常")
        c_rest = c[4:]
    elif c.startswith("oft "):
        parts.append("常")
        c_rest = c[4:]
    else:
        c_rest = c

    token_map = {
        "V": "动词",
        "n": "名词宾语",
        "ADJ": "形容词",
        "ADV": "副词",
        "prep": "介词",
        "to-inf": "不定式",
        "-ing": "动名词",
        "that": "that从句",
        "be V-ed": "被动语态",
    }
    tokens = c_rest.split()
    mapped = [token_map.get(t, t) for t in tokens]
    if mapped != tokens:
        return "".join(parts) + " + ".join(mapped)
    return ""


def humanize_collins_grammar(raw_gram: str) -> str:
    """Keep original Collins grammar/collocation text and append [Chinese explanation]."""
    if not raw_gram:
        return ""
    # Split on 【语法信息】： or 【搭配模式】： while keeping the label
    chunks = re.split(r"(【[^】]+】：)", raw_gram)
    out = []
    i = 0
    while i < len(chunks):
        chunk = chunks[i].strip()
        if not chunk:
            i += 1
            continue
        if chunk.startswith("【") and chunk.endswith("】：") and i + 1 < len(chunks):
            code = chunks[i + 1].strip()
            expl = _explain_grammar_code(code)
            if expl:
                out.append(f"{chunk}{code} [{expl}]")
            else:
                out.append(f"{chunk}{code}")
            i += 2
        else:
            expl = _explain_grammar_code(chunk)
            out.append(f"{chunk} [{expl}]" if expl else chunk)
            i += 1
    return " · ".join(out)


class _MiniNode:
    """Small dependency-free DOM node used to parse one Collins entry at a time."""

    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str = "", attrs=None, parent=None):
        self.tag = tag.lower()
        self.attrs = {str(k).lower(): str(v or "") for k, v in (attrs or [])}
        self.children = []
        self.parent = parent

    def classes(self):
        return set(self.attrs.get("class", "").split())

    def get_text(self) -> str:
        parts = []
        for child in self.children:
            if isinstance(child, str):
                parts.append(child)
            else:
                parts.append(child.get_text())
        return re.sub(r"\s+", " ", "".join(parts)).strip()

    def walk(self):
        for child in self.children:
            if isinstance(child, _MiniNode):
                yield child
                yield from child.walk()

    def find_all(self, tag=None, class_name=None, id_prefix=None):
        tag = tag.lower() if tag else None
        matches = []
        for node in self.walk():
            if tag and node.tag != tag:
                continue
            if class_name and class_name not in node.classes():
                continue
            if id_prefix and not node.attrs.get("id", "").startswith(id_prefix):
                continue
            matches.append(node)
        return matches


class _MiniHTMLParser(HTMLParser):
    """Tolerant HTML-to-tree parser; ignores malformed end tags."""

    _VOID = {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _MiniNode("root")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _MiniNode(tag, attrs, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag.lower() not in self._VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = _MiniNode(tag, attrs, self.stack[-1])
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag):
        tag = tag.lower()
        for pos in range(len(self.stack) - 1, 0, -1):
            if self.stack[pos].tag == tag:
                del self.stack[pos:]
                return

    def handle_data(self, data):
        if data:
            self.stack[-1].children.append(data)


def _parse_html(raw_html: str) -> _MiniNode:
    parser = _MiniHTMLParser()
    parser.feed(raw_html)
    parser.close()
    return parser.root


def _caption_definition_text(caption: _MiniNode) -> str:
    """Read the English definition while omitting Collins UI labels and metadata."""
    parts = []

    def visit(node):
        for child in node.children:
            if isinstance(child, str):
                parts.append(child)
                continue
            classes = child.classes()
            if (
                classes.intersection({"num", "st", "text_blue"})
                or child.attrs.get("id", "").startswith("word_gram_")
                or "word_gram" in classes
            ):
                continue
            visit(child)

    visit(caption)
    text = re.sub(r"\s+", " ", "".join(parts)).strip()
    return re.sub(r"【(?:语法信息|搭配模式|STYLE标签)】：.*$", "", text).strip()


def _ripemd128(data: bytes) -> bytes:
    def f(j, x, y, z):
        if j < 16:
            return x ^ y ^ z
        if j < 32:
            return (x & y) | (~x & z)
        if j < 48:
            return (x | ~y) ^ z
        return (x & z) | (y & ~z)

    def K(j):
        return [0x00000000, 0x5A827999, 0x6ED9EBA1, 0x8F1BBCDC][j // 16]

    def Kp(j):
        return [0x50A28BE6, 0x5C4DD124, 0x6D703EF3, 0x00000000][j // 16]

    r = [
        0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15,
        7, 4, 13, 1, 10, 6, 15, 3, 12, 0, 9, 5, 2, 14, 11, 8,
        3, 10, 14, 4, 9, 15, 8, 1, 2, 7, 0, 6, 13, 11, 5, 12,
        1, 9, 11, 10, 0, 8, 12, 4, 13, 3, 7, 15, 14, 5, 6, 2,
    ]
    rp = [
        5, 14, 7, 0, 9, 2, 11, 4, 13, 6, 15, 8, 1, 10, 3, 12,
        6, 11, 3, 7, 0, 13, 5, 10, 14, 15, 8, 12, 4, 9, 1, 2,
        15, 5, 1, 3, 7, 14, 6, 9, 11, 8, 12, 2, 10, 0, 4, 13,
        8, 6, 4, 1, 3, 11, 15, 0, 5, 12, 2, 13, 9, 7, 10, 14,
    ]
    s = [
        11, 14, 15, 12, 5, 8, 7, 9, 11, 13, 14, 15, 6, 7, 9, 8,
        7, 6, 8, 13, 11, 9, 7, 15, 7, 12, 15, 9, 11, 7, 13, 12,
        11, 13, 6, 7, 14, 9, 13, 15, 14, 8, 13, 6, 5, 12, 7, 5,
        11, 12, 14, 15, 14, 15, 9, 8, 9, 14, 5, 6, 8, 6, 5, 12,
    ]
    sp = [
        8, 9, 9, 11, 13, 15, 15, 5, 7, 7, 8, 11, 14, 14, 12, 6,
        9, 13, 15, 7, 12, 8, 9, 11, 7, 7, 12, 7, 6, 15, 13, 11,
        9, 7, 15, 11, 8, 6, 6, 14, 12, 13, 5, 14, 13, 13, 7, 5,
        15, 5, 8, 11, 14, 14, 6, 14, 6, 9, 12, 9, 12, 5, 15, 8,
    ]

    def rol(x, n):
        return ((x << n) | (x >> (32 - n))) & 0xFFFFFFFF

    ml = len(data) * 8
    msg = data + b"\x80"
    while (len(msg) % 64) != 56:
        msg += b"\x00"
    msg += struct.pack("<Q", ml)
    h0, h1, h2, h3 = 0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476
    for i in range(0, len(msg), 64):
        X = struct.unpack("<16I", msg[i : i + 64])
        al, bl, cl, dl = h0, h1, h2, h3
        ar, br, cr, dr = h0, h1, h2, h3
        for j in range(64):
            t = rol((al + f(j, bl, cl, dl) + X[r[j]] + K(j)) & 0xFFFFFFFF, s[j])
            al, dl, cl, bl = dl, cl, bl, t
            t = rol((ar + f(63 - j, br, cr, dr) + X[rp[j]] + Kp(j)) & 0xFFFFFFFF, sp[j])
            ar, dr, cr, br = dr, cr, br, t
        t = (h1 + cl + dr) & 0xFFFFFFFF
        h1 = (h2 + dl + ar) & 0xFFFFFFFF
        h2 = (h3 + al + br) & 0xFFFFFFFF
        h3 = (h0 + bl + cr) & 0xFFFFFFFF
        h0 = t
    return struct.pack("<4I", h0, h1, h2, h3)


def _fast_decrypt(data: bytes, key: bytes) -> bytes:
    b = bytearray(data)
    previous = 0x36
    kl = len(key)
    for i in range(len(b)):
        t = ((b[i] >> 4 | b[i] << 4) & 0xFF) ^ previous ^ (i & 0xFF) ^ key[i % kl]
        previous = b[i]
        b[i] = t
    return bytes(b)


def load_mdx_entries(mdx_path: Path):
    """Decode all (word, raw_html) pairs from a Collins MDict 2.0 .mdx file."""
    with mdx_path.open("rb") as f:
        hl = struct.unpack(">I", f.read(4))[0]
        f.seek(4 + hl + 4)
        nb, _ne, _kds, kcs, kc = struct.unpack(">5Q", f.read(40))
        f.read(4)
        kbi = f.read(kcs)
        kbd = zlib.decompress(_fast_decrypt(kbi[8:], _ripemd128(kbi[4:8] + b"\x95\x36\x00\x00")))

        off = 0
        kb_list = []
        for _ in range(nb):
            nent = struct.unpack(">Q", kbd[off : off + 8])[0]
            off += 8
            fl = struct.unpack(">H", kbd[off : off + 2])[0]
            off += 2 + fl + 1
            ll = struct.unpack(">H", kbd[off : off + 2])[0]
            off += 2 + ll + 1
            cs, ds = struct.unpack(">2Q", kbd[off : off + 16])
            off += 16
            kb_list.append((nent, cs, ds))

        kb_data = f.read(kc)
        pos = 0
        keys = []
        for _nent, cs, _ds in kb_list:
            raw_blk = zlib.decompress(kb_data[pos : pos + cs][8:])
            pos += cs
            p = 0
            while p < len(raw_blk):
                rid = struct.unpack(">Q", raw_blk[p : p + 8])[0]
                p += 8
                end = raw_blk.index(b"\x00", p)
                word = raw_blk[p:end].decode("utf-8", "replace")
                p = end + 1
                keys.append((rid, word))

        nrb, _nre, _ris, _rts = struct.unpack(">4Q", f.read(32))
        rbs = [struct.unpack(">2Q", f.read(16)) for _ in range(nrb)]
        buf = bytearray()
        for cs, _ds in rbs:
            buf.extend(zlib.decompress(f.read(cs)[8:]))

    entries = []
    for idx, (start, word) in enumerate(keys):
        end = keys[idx + 1][0] if idx + 1 < len(keys) else len(buf)
        raw_html = buf[start:end].decode("utf-8", "replace")
        entries.append((word, raw_html))
    return entries


def parse_collins_html(raw_html: str) -> dict:
    """Extract star rating, senses, POS, definitions, grammar tags, and bilingual examples."""
    root = _parse_html(raw_html)
    star_match = re.search(
        r"<font\b[^>]*\bcolor\s*=\s*[\"']?gold[\"']?[^>]*>(.*?)</font>",
        raw_html,
        re.IGNORECASE | re.DOTALL,
    )
    stars = re.sub(r"<[^>]+>", "", star_match.group(1)).strip() if star_match else ""

    senses = []
    for block in root.find_all("div", class_name="collins_en_cn"):
        captions = block.find_all("div", class_name="caption")
        cap = captions[0] if captions else None
        if not cap:
            continue
        pos_els = cap.find_all("span", class_name="st")
        cn_els = cap.find_all("span", class_name="text_blue")
        pos_text = pos_els[0].get_text() if pos_els else ""
        cn_text = cn_els[0].get_text() if cn_els else ""

        gram_parts = []
        for gdiv in cap.find_all("div", id_prefix="word_gram_"):
            txt = gdiv.get_text()
            if txt:
                gram_parts.append(humanize_collins_grammar(txt))

        en_def = _caption_definition_text(cap)

        examples = []
        for li in block.find_all("li"):
            ps = li.find_all("p")
            if len(ps) >= 2:
                ex_en = ps[0].get_text()
                ex_cn = ps[1].get_text()
                if ex_en:
                    examples.append({"en": ex_en, "cn": ex_cn})
            elif len(ps) == 1:
                ex_en = ps[0].get_text()
                if ex_en:
                    examples.append({"en": ex_en, "cn": ""})

        senses.append({
            "pos": pos_text,
            "cn": cn_text,
            "en_def": en_def,
            "grammar": " · ".join(gram_parts),
            "examples": examples[:2],
        })

    return {"stars": stars, "senses": senses[:5]}


def compact_browser_entry(entry: dict) -> dict:
    """Reduce a parsed entry to the fields needed by the offline HTML dictionary."""
    senses = []
    for sense in (entry.get("senses") or [])[:3]:
        examples = [
            {"en": ex.get("en", ""), "cn": ex.get("cn", "")}
            for ex in (sense.get("examples") or [])[:1]
            if ex.get("en")
        ]
        item = {
            "p": sense.get("pos", ""),
            "c": sense.get("cn", ""),
            "e": sense.get("en_def", ""),
        }
        if sense.get("grammar"):
            item["g"] = sense["grammar"]
        if examples:
            item["x"] = examples
        senses.append(item)
    return {
        "w": entry.get("headword", ""),
        "s": entry.get("stars", ""),
        "d": senses,
    }


class CollinsDictionary:
    """Lookup wrapper using SQLite when supplied, otherwise an in-memory MDX index."""

    def __init__(self, mdx_path: Optional[Path] = None, db_path: Optional[Path] = None):
        self.mdx_path = Path(mdx_path) if mdx_path else None
        if db_path:
            self.db_path = Path(db_path)
        elif self.mdx_path:
            self.db_path = self.mdx_path.with_suffix(".sqlite")
        else:
            self.db_path = None

        self.conn = None
        self._memory_entries = None
        if self.db_path and self.db_path.exists():
            self.conn = sqlite3.connect(str(self.db_path))
        elif self.mdx_path and self.mdx_path.exists():
            # Keep the source skill lean: parse the dictionary in memory only for this run.
            self._memory_entries = {
                word.strip().lower(): raw
                for word, raw in load_mdx_entries(self.mdx_path)
                if word.strip()
            }

    def _build_sqlite(self):
        entries = load_mdx_entries(self.mdx_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        cur = conn.cursor()
        cur.execute("CREATE TABLE IF NOT EXISTS entries (word_lower TEXT PRIMARY KEY, word TEXT, raw_html TEXT)")
        cur.executemany(
            "INSERT OR IGNORE INTO entries (word_lower, word, raw_html) VALUES (?, ?, ?)",
            [(w.strip().lower(), w.strip(), h) for w, h in entries if w.strip()],
        )
        conn.commit()
        conn.close()

    def _query_exact(self, key: str) -> Optional[dict]:
        word = raw_html = None
        if self.conn:
            cur = self.conn.cursor()
            row = cur.execute(
                "SELECT word, raw_html FROM entries WHERE word_lower = ?", (key.lower(),)
            ).fetchone()
            if row:
                word, raw_html = row
        elif self._memory_entries is not None:
            raw_html = self._memory_entries.get(key.lower())
            word = key
        if not word or raw_html is None:
            return None
        if raw_html.startswith("@@@LINK="):
            target = raw_html.split("=", 1)[1].strip()
            if self.conn:
                row2 = cur.execute(
                    "SELECT word, raw_html FROM entries WHERE word_lower = ?",
                    (target.lower(),),
                ).fetchone()
                if row2:
                    word, raw_html = row2
            elif self._memory_entries is not None:
                linked = self._memory_entries.get(target.lower())
                if linked is not None:
                    word, raw_html = target, linked
        parsed = parse_collins_html(raw_html)
        parsed["headword"] = word
        return parsed

    def lookup(self, term: str) -> Optional[dict]:
        """Lookup a word or phrase with simple inflection/phrasal fallback."""
        if (not self.conn and self._memory_entries is None) or not term:
            return None
        clean = term.strip()
        candidates = [clean]
        for base in list(candidates):
            b = base.lower()
            if b.endswith("ies") and len(b) > 4:
                candidates.append(b[:-3] + "y")
            if b.endswith("es") and len(b) > 3:
                candidates.append(b[:-2])
            if b.endswith("s") and len(b) > 3:
                candidates.append(b[:-1])
            if b.endswith("ing") and len(b) > 5:
                candidates.extend([b[:-3], b[:-3] + "e"])
            if b.endswith("ed") and len(b) > 4:
                candidates.extend([b[:-2], b[:-1]])

        for cand in candidates:
            res = self._query_exact(cand)
            if res and res.get("senses"):
                return res
        return None

    def browser_index(self) -> list:
        """Export a compact, JSON-serializable index of the full Collins dictionary."""
        if self.conn:
            cur = self.conn.cursor()
            rows = cur.execute(
                "SELECT word, raw_html FROM entries ORDER BY word_lower"
            ).fetchall()
        elif self._memory_entries is not None:
            rows = sorted(self._memory_entries.items())
        else:
            return []
        exported = []
        for word, raw_html in rows:
            if not word or raw_html.startswith("@@@LINK="):
                continue
            try:
                parsed = parse_collins_html(raw_html)
            except Exception:
                continue
            if not parsed.get("senses"):
                continue
            parsed["headword"] = word
            exported.append(compact_browser_entry(parsed))
        return exported

    def close(self):
        if self.conn:
            self.conn.close()
            self.conn = None
        self._memory_entries = None
