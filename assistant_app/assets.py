from __future__ import annotations

import csv
import io
import json
import math
import re
import threading
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path

from assistant_app.models import digest, now, uid
from assistant_app import embeddings
from assistant_app.store import Store

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 20000
_IMPORT_LOCK = threading.Lock()


def tokens(text):
    words = re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]+", text.casefold())
    result = []
    for word in words:
        if re.fullmatch(r"[\u4e00-\u9fff]+", word):
            result.extend(word[i:i + 2] for i in range(max(1, len(word) - 1)))
        else:
            result.append(word)
    return result


class Assets:
    def __init__(self, store: Store, root: Path):
        self.store, self.root = store, root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def import_file(self, workspace, name, content: bytes):
        # Upload parsing runs on worker threads; assign versions serially.
        with _IMPORT_LOCK:
            return self._import_file(workspace, name, content)

    def _import_file(self, workspace, name, content: bytes):
        if len(content) > MAX_BYTES:
            raise ValueError("单个文件不能超过 2 MiB")
        name = name.replace("\\", "/").rsplit("/", 1)[-1]
        suffix = Path(name).suffix.lower()
        if suffix not in (".txt", ".md", ".pdf", ".csv", ".json"):
            raise ValueError("仅支持 MD/TXT、文本 PDF、CSV 和 JSON")
        existing = self.store.asset_versions(workspace, name)
        content_hash = digest(content.hex())
        retrieval = embeddings.configuration()
        for old in existing:
            if old["content_hash"] == content_hash and (retrieval["method"] == "lexical" or
                    (old.get("embedding", {}).get("status") == "ready" and old["embedding"].get("version") == retrieval["version"])):
                return old
        asset = {"id": uid("asset"), "workspace": workspace, "name": name,
                 "version": max((a["version"] for a in existing), default=0) + 1,
                 "content_hash": content_hash, "size": len(content), "created_at": now(),
                 "status": "ready", "kind": "document", "chunks": [], "rows": [], "columns": []}
        try:
            if suffix == ".pdf":
                from pypdf import PdfReader
                reader = PdfReader(io.BytesIO(content))
                if reader.is_encrypted or len(reader.pages) > 200:
                    raise ValueError("不支持加密或超过 200 页的 PDF")
                pages = [(f"page:{i}", p.extract_text() or "") for i, p in enumerate(reader.pages, 1)]
            else:
                text = content.decode("utf-8-sig")
                if "\x00" in text:
                    raise ValueError("文件包含无效空字符")
                pages = [("text", text)]
                if suffix == ".csv":
                    reader = csv.DictReader(io.StringIO(text))
                    if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
                        raise ValueError("CSV 必须包含唯一列名")
                    rows = []
                    for row in reader:
                        if None in row or any(v is None for v in row.values()):
                            raise ValueError("CSV 行列数不一致")
                        rows.append(row)
                        if len(rows) > MAX_ROWS:
                            raise ValueError("表格超过 20000 行")
                    asset.update(kind="table", rows=rows, columns=reader.fieldnames)
                if suffix == ".json":
                    def reject_constant(value):
                        raise ValueError(f"JSON 不允许非有限常量 {value}")
                    value = json.loads(text, parse_constant=reject_constant)
                    if isinstance(value, list) and value and all(isinstance(r, dict) for r in value):
                        if len(value) > MAX_ROWS or any(isinstance(v, (dict, list)) for row in value for v in row.values()):
                            raise ValueError("JSON 表格只支持最多 20000 行标量字段")
                        asset.update(kind="table", rows=value, columns=sorted(set().union(*(r.keys() for r in value))))
            if sum(len(t) for _, t in pages) > MAX_BYTES * 3:
                raise ValueError("解析文本超出限制")
            for location, text in pages:
                lines = text.splitlines()
                for start in range(0, len(lines), 12):
                    chunk_text = "\n".join(lines[start:start + 12]).strip()
                    if not chunk_text:
                        continue
                    for offset in range(0, len(chunk_text), 1200):
                        asset["chunks"].append({"id": f"{asset['id']}:{len(asset['chunks']) + 1}",
                                                "location": f"{location}/lines:{start + 1}-{min(start + 12, len(lines))}/offset:{offset}",
                                                "text": chunk_text[offset:offset + 1200]})
            if not asset["chunks"]:
                raise ValueError("未提取到文本，扫描 PDF 需要另行 OCR")
            if asset["kind"] == "table":
                profile = {}
                for column in asset["columns"]:
                    values = [r.get(column) for r in asset["rows"]]
                    present = [v for v in values if v is not None and str(v).strip()]
                    def is_number(value):
                        try:
                            return Decimal(str(value)).is_finite()
                        except InvalidOperation:
                            return False
                    profile[column] = {"missing": len(values) - len(present), "numeric": sum(is_number(v) for v in present),
                                       "inferred_type": "number" if present and all(is_number(v) for v in present) else "text"}
                asset["profile"] = profile
        except Exception as exc:
            asset.update(status="failed", error=str(exc))
        asset["embedding"] = {**retrieval, "status": "not_configured"}
        if asset["status"] == "ready" and retrieval["method"] == "hybrid":
            try:
                if len(asset["chunks"]) > 400:
                    raise ValueError("embedding_limit_400_chunks")
                asset["vectors"] = embeddings.embed([c["text"] for c in asset["chunks"]])
                asset["embedding"]["status"] = "ready"
            except Exception as exc:
                # Parsing remains usable; retrieval explicitly records lexical fallback.
                asset["embedding"].update(status="failed", error=type(exc).__name__ + ": embedding index unavailable")
        path = self.root / f"{asset['id']}{suffix}"
        path.write_bytes(content)
        asset["file"] = path.name
        return self.store.put("asset", asset)

    @staticmethod
    def public(asset):
        return {k: v for k, v in asset.items() if k not in ("rows", "chunks", "file", "vectors")}

    def search(self, assets, query, limit=5):
        config = embeddings.configuration()
        eligible = [a for a in assets if a.get("embedding", {}).get("status") == "ready" and
                    a["embedding"].get("version") == config["version"]]
        vector, warning = None, None
        if config["method"] == "hybrid":
            try:
                if not eligible:
                    raise ValueError("no_matching_embedding_index")
                vector = embeddings.embed([query])[0]
            except Exception as exc:
                warning = "embedding unavailable; lexical fallback: " + type(exc).__name__
        citations, rank_warning = self.rank(assets, query, limit, vector, {a["id"] for a in eligible})
        return {"query": query, "method": "hybrid" if vector is not None else "lexical", "warning": warning or rank_warning,
                "citations": citations, "evidence_status": "FOUND" if citations else "INSUFFICIENT"}

    @staticmethod
    def rank(assets, query, limit=5, vector=None, eligible_ids=None, vector_only=False):
        """Shared production ranking kernel; offline evaluation supplies cached real embeddings.

        vector_only is an evaluation ablation, not a new model-controlled runtime option.
        """
        terms = Counter(tokens(query))
        eligible_ids = {a["id"] for a in assets} if eligible_ids is None else eligible_ids
        warning = None
        results = []
        for asset in assets:
            for index, chunk in enumerate(asset["chunks"]):
                chunk_terms = Counter(tokens(chunk["text"]))
                score = sum(min(n, chunk_terms[t]) for t, n in terms.items()) / math.sqrt(max(1, sum(chunk_terms.values())))
                if query.strip() and query.casefold().strip() in chunk["text"].casefold():
                    score += 2
                if vector_only:
                    score = 0
                if vector is not None and asset["id"] in eligible_ids:
                    try:
                        score += max(0, embeddings.cosine(vector, asset["vectors"][index]) - 0.3)
                    except ValueError:
                        warning = "embedding dimensions changed; affected source uses lexical retrieval"
                if score > 0:
                    results.append({"asset_id": asset["id"], "version": asset["version"], "name": asset["name"],
                                    "chunk_id": chunk["id"], "location": chunk["location"], "quote": chunk["text"], "score": round(score, 4)})
        return sorted(results, key=lambda r: (-r["score"], r["chunk_id"]))[:limit], warning


def analyze_table(asset, group_by=None, value_column=None, filters=None):
    if asset["kind"] != "table":
        raise ValueError("asset_not_table")
    columns = asset["columns"]
    for col in (group_by, value_column):
        if col and col not in columns:
            raise ValueError(f"未知列 {col}；可用列：{columns}")
    filters = filters or []
    if len(filters) > 10:
        raise ValueError("最多 10 个筛选条件")
    for f in filters:
        if set(f) != {"column", "op", "value"} or f["column"] not in columns or f["op"] not in ("eq", "contains", "gt", "gte", "lt", "lte"):
            raise ValueError("筛选条件必须指定有效的 column/op/value")

    def matches(row):
        for f in filters:
            value = row.get(f["column"])
            op, target = f["op"], f["value"]
            if op == "eq" and str(value) != str(target):
                return False
            if op == "contains" and str(target) not in str(value or ""):
                return False
            if op in ("gt", "gte", "lt", "lte"):
                try:
                    a, b = Decimal(str(value)), Decimal(str(target))
                    if not a.is_finite() or not b.is_finite():
                        raise ValueError("非有限数值")
                except (InvalidOperation, ValueError):
                    return False
                if not {"gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b}[op]:
                    return False
        return True

    rows = [r for r in asset["rows"] if matches(r)]
    groups = {}
    missing, invalid = 0, 0
    for row in rows:
        key = str(row.get(group_by, "<缺失>")) if group_by else "全部"
        group = groups.setdefault(key, {"count": 0, "values": []})
        group["count"] += 1
        if value_column:
            value = row.get(value_column)
            if value is None or str(value).strip() == "":
                missing += 1
            else:
                try:
                    number = Decimal(str(value))
                    if not number.is_finite():
                        raise InvalidOperation
                    group["values"].append(number)
                except InvalidOperation:
                    invalid += 1
    output = []
    for key, group in sorted(groups.items()):
        values = group["values"]
        output.append({"group": key, "count": group["count"], "numeric_count": len(values),
                       "sum": str(sum(values, Decimal(0))) if value_column and values else None,
                       "mean": str(sum(values, Decimal(0)) / len(values)) if values else None})
    counts = Counter(json.dumps(row, sort_keys=True, ensure_ascii=False) for row in rows)
    return {"asset_id": asset["id"], "version": asset["version"], "content_hash": asset["content_hash"],
            "total_rows": len(asset["rows"]), "matched_rows": len(rows), "group_by": group_by,
            "value_column": value_column, "filters": filters, "missing_numeric": missing, "invalid_numeric": invalid,
            "duplicate_rows": sum(n - 1 for n in counts.values()), "groups": output[:100], "groups_truncated": len(output) > 100,
            "calculation": "Decimal; count 包含匹配行，sum/mean 仅包含有效数值；缺失或非法值单独报告"}
