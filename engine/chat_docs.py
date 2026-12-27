"""AI 助手的文档模式（12-12）。

上传：用户选的文档在后端抽成文字，附给模型。抽出来的文字只放在后端内存里（重启就没有了），不写库、不落盘。
生成：用户点“存为文档”时把助手的某条回复写成一个文件。写到设置页“数据与存储 → 高级设置”里定的文件夹
（assistant_docs_dir，留空就是数据目录下的 assistant_docs；每次保存时现读，改了不用重启），
文件名里的路径符和特殊字符换成下划线，已有同名文件不覆盖、另起序号。Word 文件由这里自己拼（标准库 zipfile），
不依赖 python-docx。"""
from __future__ import annotations

import io
import itertools
import os
import re
import time
import zipfile
from pathlib import Path
from threading import Lock
from typing import Any, Dict, List, Optional, Tuple
from xml.etree import ElementTree
from xml.sax.saxutils import escape

from project_config import get_assistant_docs_dir

MAX_DOCS = 6
MAX_CHARS = 30000            # 每份文档最多读入这么多字
MAX_TOTAL_CHARS = 60000      # 一问附给模型的文档文字总共不超过这么多字，先上传的先附
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
TEXT_EXT = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log", ".py", ".m", ".tex", ".bib", ".yaml", ".yml", ".xml", ".ini"}
SUPPORTED = sorted(TEXT_EXT | {".docx", ".pdf"})
FORMATS = ("docx", "md")
FORMAT_LABELS = {"docx": "Word", "md": "Markdown"}
WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

_lock = Lock()
_docs: Dict[str, Dict[str, Dict[str, Any]]] = {}     # 对话键 → 文档号 → {name, text, chars, truncated, order}
_ids = itertools.count(1)                            # 文档号和先后次序都从这个计数器出：时间戳在同一刻会相同，
                                                    # “时间戳加份数”当编号还会在同一毫秒里撞号（12-12 测试里撞到过）


# ---------------------------------------------------------------- 读文档
def default_folder() -> Path:
    """“存为文档”写到哪：设置页里定的文件夹，没定就是数据目录下的 assistant_docs。"""
    return get_assistant_docs_dir()


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16", "gb18030"):
        try:
            text = data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
        # 没有 BOM 的 utf-16 多半也能“解”出来，但是乱码：只认带 BOM 的
        if encoding == "utf-16" and data[:2] not in (b"\xff\xfe", b"\xfe\xff"):
            continue
        return text
    return data.decode("utf-8", errors="replace")


def _docx_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if sum(info.file_size for info in archive.infolist()) > 4 * MAX_UPLOAD_BYTES:
            raise ValueError("这个 Word 文档解压后太大")
        xml = archive.read("word/document.xml")
    root = ElementTree.fromstring(xml)
    paragraphs = []
    for paragraph in root.iter(WORD_NS + "p"):
        text = "".join(node.text or "" for node in paragraph.iter(WORD_NS + "t"))
        if text.strip():
            paragraphs.append(text.strip())
    return "\n".join(paragraphs)


def _pdf_text(data: bytes) -> str:
    """PDF 要靠现成的库：先找 pypdf，再找 PyMuPDF（fitz）；都没有就明说读不了。"""
    try:
        import pypdf  # noqa: PLC0415
        reader = pypdf.PdfReader(io.BytesIO(data))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001 加了密、坏了的 PDF
        raise ValueError("这个 PDF 读不出文字（可能加了密，或者是扫描件）") from exc
    try:
        import fitz  # noqa: PLC0415
        with fitz.open(stream=data, filetype="pdf") as document:
            return "\n".join(page.get_text() for page in document)
    except ImportError:
        raise ValueError("当前运行时没有 PDF 解析库，读不了 PDF；可以另存为 Word 或文本再上传") from None
    except Exception as exc:  # noqa: BLE001
        raise ValueError("这个 PDF 读不出文字（可能加了密，或者是扫描件）") from exc


def extract_text(filename: str, data: bytes) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix in TEXT_EXT:
        return _decode(data)
    if suffix == ".docx":
        return _docx_text(data)
    if suffix == ".pdf":
        return _pdf_text(data)
    raise ValueError("不支持这个格式。可以上传：" + " ".join(SUPPORTED))


# ---------------------------------------------------------------- 这一问附了哪些文档
def _safe_name(filename: str) -> str:
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(filename or "")).strip(" .")[:120]


def _summary(doc: Dict[str, Any]) -> Dict[str, Any]:
    return {key: doc[key] for key in ("id", "name", "chars", "truncated")}


def clear_workspace():
    """Uploads in memory are private to the currently linked workspace."""
    with _lock:
        _docs.clear()


def list_documents(conversation: str) -> List[Dict[str, Any]]:
    with _lock:
        bucket = _docs.get(conversation) or {}
        return [_summary(doc) for doc in sorted(bucket.values(), key=lambda item: item["order"])]


class WorkspaceChanged(RuntimeError):
    """A pending upload belongs to the workspace that the user just left."""


def add_documents(conversation: str, files: List[Tuple[str, bytes]], *, workspace=None) -> Dict[str, Any]:
    """逐个处理，一份读不了不影响别的；读不了的写在 errors 里。返回现在的清单和错误。"""
    errors: List[str] = []
    with _lock:
        if workspace is not None:
            import database

            if workspace is not database.engine:
                raise WorkspaceChanged("工作区已切换，请重新上传文档。")
        bucket = _docs.setdefault(conversation, {})
        for filename, data in files:
            name = _safe_name(filename)
            if not name:
                errors.append(f"{filename}：文件名不合法")
                continue
            if len(data) > MAX_UPLOAD_BYTES:
                errors.append(f"{name}：超过 {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
                continue
            # 同名再传一次算更新：换掉先传的那份（顺序沿用先传时的位置），不占两份，份数满了也能更新。
            # 真正换掉放在读出文字之后，这次没读出来的不会把先传的那份弄丢
            earlier = next((doc for doc in bucket.values() if doc["name"] == name), None)
            if earlier is None and len(bucket) >= MAX_DOCS:
                errors.append(f"{name}：最多同时放 {MAX_DOCS} 份文档，先移除几份再传")
                continue
            try:
                text = extract_text(name, data).replace("\x00", "").strip()
            except Exception as exc:  # noqa: BLE001 一份读不了不影响别的
                errors.append(f"{name}：{str(exc) or type(exc).__name__}"[:200])
                continue
            if not text:
                errors.append(f"{name}：没有读出文字（扫描件没有文字层，或者文档是空的）")
                continue
            if earlier is not None:
                bucket.pop(earlier["id"])
            number = next(_ids)
            doc = {"id": f"d{number:x}", "name": name, "text": text[:MAX_CHARS],
                   "chars": min(len(text), MAX_CHARS), "truncated": len(text) > MAX_CHARS,
                   "order": earlier["order"] if earlier is not None else number}
            bucket[doc["id"]] = doc
        docs = [_summary(doc) for doc in sorted(bucket.values(), key=lambda item: item["order"])]
    return {"docs": docs, "errors": errors}


def remove_document(conversation: str, doc_id: str) -> bool:
    with _lock:
        return (_docs.get(conversation) or {}).pop(doc_id, None) is not None


def documents_context(conversation: str) -> Tuple[List[Dict[str, Any]], int]:
    """附给模型的文档（按上传顺序）和没附上的份数：总数超过 MAX_TOTAL_CHARS 时，后面的这一问不附。"""
    with _lock:
        docs = sorted((_docs.get(conversation) or {}).values(), key=lambda item: item["order"])
    context, used = [], 0
    for doc in docs:
        if used + len(doc["text"]) > MAX_TOTAL_CHARS and context:
            break
        context.append({"文件名": doc["name"], "字数": doc["chars"],
                        **({"说明": "文档较长，只读了前面一部分"} if doc["truncated"] else {}),
                        "内容": doc["text"]})
        used += len(doc["text"])
    return context, len(docs) - len(context)


def build_docs_snapshot(conversation: str, tasks_snapshot: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """文档模式的上下文：上传的文档，加上（选了任务时的）任务快照，结构和只读快照一样（任务概览 + 任务详细快照），
    这样“已查阅…”那几项摘要照常认得出来。"""
    documents, omitted = documents_context(conversation)
    snapshot: Dict[str, Any] = dict(tasks_snapshot or {})
    snapshot["用户上传的文档"] = documents
    if omitted:
        snapshot["没附上的文档"] = f"还有 {omitted} 份文档因为总长度超限，这一问没有附上"
    return snapshot


# ---------------------------------------------------------------- 存文档
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_BULLET = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_ORDERED = re.compile(r"^(\s*)(\d+)[.、)]\s+(.*)$")
_ROW = re.compile(r"^\s*\|(.*)\|\s*$")
_RULE = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})\s*(\S*)\s*$")
_INLINE = re.compile(r"(\*\*[^*\n]+\*\*|`[^`\n]+`|\[[^\]\n]+\]\([^)\n]+\)|~~[^~\n]+~~|(?<![\w*])\*[^*\s\n][^*\n]*\*(?!\*))")


def _is_separator(line: str) -> bool:
    inner = _ROW.match(line)
    if not inner:
        return False
    cells = [cell.strip() for cell in inner.group(1).strip().strip("|").split("|")]
    return bool(cells) and all(re.fullmatch(r":?-{1,}:?", cell) for cell in cells if cell) and any(cell for cell in cells)


def _cells(line: str) -> List[str]:
    return [cell.strip() for cell in _ROW.match(line).group(1).strip().strip("|").split("|")]


def _blocks(markdown: str) -> List[Tuple[str, Any]]:
    """把 Markdown 切成块：(种类, 内容)。种类有 p、h、li、code、table、quote、hr。"""
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: List[Tuple[str, Any]] = []
    paragraph: List[str] = []

    def flush() -> None:
        if paragraph:
            blocks.append(("p", "\n".join(paragraph).strip()))
            paragraph.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        fence = _FENCE.match(line)
        if fence:
            flush()
            mark, body = fence.group(1)[0], []
            i += 1
            while i < len(lines) and not re.match(r"^\s*" + re.escape(mark) + "{" + str(len(fence.group(1))) + r",}\s*$", lines[i]):
                body.append(lines[i])
                i += 1
            blocks.append(("code", "\n".join(body)))
            i += 1
            continue
        if not line.strip():
            flush()
            i += 1
            continue
        if _ROW.match(line) and i + 1 < len(lines) and _is_separator(lines[i + 1]):
            flush()
            rows = [_cells(line)]
            i += 2
            while i < len(lines) and _ROW.match(lines[i]):
                rows.append(_cells(lines[i]))
                i += 1
            blocks.append(("table", rows))
            continue
        heading = _HEADING.match(line)
        if heading:
            flush()
            blocks.append(("h", (min(len(heading.group(1)), 4), heading.group(2))))
            i += 1
            continue
        if _RULE.match(line):
            flush()
            blocks.append(("hr", None))
            i += 1
            continue
        if line.lstrip().startswith(">"):
            flush()
            body = []
            while i < len(lines) and lines[i].lstrip().startswith(">"):
                body.append(lines[i].lstrip()[1:].lstrip())
                i += 1
            blocks.append(("quote", "\n".join(body)))
            continue
        item = _BULLET.match(line) or _ORDERED.match(line)
        if item:
            flush()
            depth = len(item.group(1).replace("\t", "  ")) // 2
            if _ORDERED.match(line):
                blocks.append(("li", (f"{item.group(2)}. ", item.group(3), depth)))
            else:
                blocks.append(("li", ("• ", item.group(2), depth)))
            i += 1
            continue
        paragraph.append(line.rstrip())
        i += 1
    flush()
    return blocks


def _runs(text: str, force_bold: bool = False) -> List[Tuple[str, bool, bool, bool, bool]]:
    """行内样式 → (文字, 粗体, 斜体, 等宽, 删除线)。链接只留文字。"""
    runs = []
    for part in _INLINE.split(text):
        if not part:
            continue
        bold = italic = mono = strike = False
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            part, bold = part[2:-2], True
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            part, mono = part[1:-1], True
        elif part.startswith("[") and part.endswith(")") and "](" in part:
            part, bold = part[1:part.index("](")], True
        elif part.startswith("~~") and part.endswith("~~") and len(part) > 4:
            part, strike = part[2:-2], True
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            part, italic = part[1:-1], True
        runs.append((part, bold or force_bold, italic, mono, strike))
    return runs or [("", False, False, False, False)]


def _run_xml(text: str, bold: bool = False, italic: bool = False, mono: bool = False, strike: bool = False) -> str:
    props = ""
    if bold:
        props += "<w:b/><w:bCs/>"
    if italic:
        props += "<w:i/><w:iCs/>"
    if strike:
        props += "<w:strike/>"
    if mono:
        props += ('<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:eastAsia="Microsoft YaHei" w:cs="Consolas"/>'
                  '<w:sz w:val="20"/><w:szCs w:val="20"/>')
    body = "<w:br/>".join(f'<w:t xml:space="preserve">{escape(piece)}</w:t>' for piece in text.split("\n"))
    return f"<w:r>{'<w:rPr>' + props + '</w:rPr>' if props else ''}{body}</w:r>"


def _paragraph_xml(text: str, style: str = "", extra: str = "", bold: bool = False) -> str:
    props = (f'<w:pStyle w:val="{style}"/>' if style else "") + extra
    runs = "".join(_run_xml(*run) for run in _runs(text, force_bold=bold))
    return f"<w:p><w:pPr>{props}</w:pPr>{runs}</w:p>"


def _table_xml(rows: List[List[str]]) -> str:
    columns = max(len(row) for row in rows)
    width = max(1100, 9360 // columns)       # A4 正文宽约 9360 twip

    def cell(text: str, bold: bool) -> str:
        return ('<w:tc><w:tcPr><w:tcW w:w="%d" w:type="dxa"/></w:tcPr>%s</w:tc>'
                % (width, _paragraph_xml(text, extra='<w:spacing w:before="40" w:after="40"/>', bold=bold)))

    def fit(row: List[str]) -> List[str]:
        return row + [""] * (columns - len(row))

    grid = "".join(f'<w:gridCol w:w="{width}"/>' for _ in range(columns))
    head = '<w:tr><w:trPr><w:tblHeader/></w:trPr>' + "".join(cell(c, True) for c in fit(rows[0])) + "</w:tr>"
    body = "".join("<w:tr>" + "".join(cell(c, False) for c in fit(row)) + "</w:tr>" for row in rows[1:])
    return ('<w:tbl><w:tblPr><w:tblStyle w:val="TableGrid"/><w:tblW w:w="5000" w:type="pct"/>'
            '<w:tblLook w:val="04A0" w:firstRow="1" w:lastRow="0" w:firstColumn="0" w:lastColumn="0" w:noHBand="0" w:noVBand="1"/>'
            f"</w:tblPr><w:tblGrid>{grid}</w:tblGrid>{head}{body}</w:tbl>"
            '<w:p><w:pPr><w:spacing w:after="0"/></w:pPr></w:p>')


def _body_xml(markdown: str) -> str:
    parts = []
    for kind, content in _blocks(markdown):
        if kind == "p":
            parts.append(_paragraph_xml(content))
        elif kind == "h":
            parts.append(_paragraph_xml(content[1], style=f"Heading{content[0]}"))
        elif kind == "li":
            prefix, text, depth = content
            parts.append(_paragraph_xml(prefix + text, extra='<w:ind w:left="%d" w:hanging="240"/><w:spacing w:after="60"/>'
                                        % (360 * (min(depth, 4) + 1))))
        elif kind == "code":
            parts.extend(_paragraph_xml(line or " ", style="CodeBlock") for line in content.split("\n"))
            parts.append('<w:p><w:pPr><w:spacing w:after="120"/></w:pPr></w:p>')
        elif kind == "table":
            parts.append(_table_xml(content))
        elif kind == "quote":
            parts.extend(_paragraph_xml(line, style="Quote") for line in content.split("\n"))
        elif kind == "hr":
            parts.append('<w:p><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="6" w:space="1" w:color="auto"/></w:pBdr></w:pPr></w:p>')
    return "".join(parts)


_STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Microsoft YaHei" w:cs="Calibri"/>
<w:sz w:val="22"/><w:szCs w:val="22"/><w:lang w:val="en-US" w:eastAsia="zh-CN"/></w:rPr></w:rPrDefault>
<w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="312" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>
<w:qFormat/><w:pPr><w:keepNext/><w:spacing w:before="280" w:after="140"/><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/><w:sz w:val="36"/><w:szCs w:val="36"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>
<w:qFormat/><w:pPr><w:keepNext/><w:spacing w:before="240" w:after="120"/><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:b/><w:sz w:val="30"/><w:szCs w:val="30"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>
<w:qFormat/><w:pPr><w:keepNext/><w:spacing w:before="200" w:after="100"/><w:outlineLvl w:val="2"/></w:pPr><w:rPr><w:b/><w:sz w:val="26"/><w:szCs w:val="26"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading4"><w:name w:val="heading 4"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>
<w:qFormat/><w:pPr><w:keepNext/><w:spacing w:before="160" w:after="80"/><w:outlineLvl w:val="3"/></w:pPr><w:rPr><w:b/><w:sz w:val="24"/><w:szCs w:val="24"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="CodeBlock"><w:name w:val="Code Block"/><w:basedOn w:val="Normal"/>
<w:pPr><w:shd w:val="clear" w:color="auto" w:fill="F3F4F6"/><w:spacing w:before="0" w:after="0" w:line="240" w:lineRule="auto"/></w:pPr>
<w:rPr><w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:eastAsia="Microsoft YaHei" w:cs="Consolas"/><w:sz w:val="18"/><w:szCs w:val="18"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Quote"><w:name w:val="Quote"/><w:basedOn w:val="Normal"/>
<w:pPr><w:ind w:left="420"/><w:pBdr><w:left w:val="single" w:sz="12" w:space="8" w:color="BFBFBF"/></w:pBdr></w:pPr><w:rPr><w:i/><w:color w:val="595959"/></w:rPr></w:style>
<w:style w:type="table" w:styleId="TableGrid"><w:name w:val="Table Grid"/><w:tblPr><w:tblBorders>
<w:top w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:left w:val="single" w:sz="4" w:space="0" w:color="auto"/>
<w:bottom w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:right w:val="single" w:sz="4" w:space="0" w:color="auto"/>
<w:insideH w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:insideV w:val="single" w:sz="4" w:space="0" w:color="auto"/>
</w:tblBorders></w:tblPr></w:style>
</w:styles>"""

_DOCUMENT = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
             '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>%s'
             '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
             '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/>'
             '</w:sectPr></w:body></w:document>')


def markdown_to_docx(markdown: str) -> bytes:
    """Markdown → Word 文件的字节。认得标题、段落、有序无序列表、表格、代码块、引用、分隔线，行内的粗体、斜体、
    等宽、删除线和链接；公式原样当文字。"""
    body = _body_xml(str(markdown or ""))
    if not body:
        body = _paragraph_xml(" ")
    package = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            "</Types>"),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>"),
        "word/_rels/document.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            "</Relationships>"),
        "word/document.xml": _DOCUMENT % body,
        "word/styles.xml": _STYLES,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in package.items():
            archive.writestr(name, content.encode("utf-8"))
    return buffer.getvalue()


def save_document(text: str, filename: str = "", fmt: str = "md") -> Dict[str, Any]:
    """把一条回复写成文档，返回 {path, name, bytes}。位置取设置页里定的那个，只写本地盘上的绝对路径，同名文件不覆盖。"""
    fmt = str(fmt or "md").lower().lstrip(".")
    if fmt not in FORMATS:
        raise ValueError("文档格式只能是 " + "、".join(FORMAT_LABELS[value] for value in FORMATS))
    if not str(text or "").strip():
        raise ValueError("这条回复是空的，没有可保存的内容")
    target_dir = default_folder()
    if not target_dir.is_absolute() or not re.fullmatch(r"[A-Za-z]:", os.path.splitdrive(str(target_dir))[0]):
        raise ValueError("保存位置要是本地磁盘上的完整文件夹路径（例如 D:\\文档）")
    if target_dir.exists() and not target_dir.is_dir():
        raise ValueError("保存位置被一个同名文件占着，换一个文件夹")
    # 不用 Path 取主文件名：Windows 上“对比: 分析”里的冒号会被当成盘符，前面的字就丢了
    base = str(filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    stem = _safe_name(os.path.splitext(base)[0]) or f"AI助手文档_{time.strftime('%Y%m%d_%H%M')}"
    target_dir.mkdir(parents=True, exist_ok=True)
    target, serial = target_dir / f"{stem}.{fmt}", 2
    while target.exists():
        target, serial = target_dir / f"{stem} ({serial}).{fmt}", serial + 1
    payload = markdown_to_docx(text) if fmt == "docx" else str(text).encode("utf-8")
    target.write_bytes(payload)
    return {"path": str(target), "name": target.name, "bytes": len(payload), "format": fmt}
