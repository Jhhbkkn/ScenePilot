"""Optional operator-configured OpenAI-compatible embedding connector.

URLs and credentials never come from model arguments or uploaded documents.
"""
from __future__ import annotations

import math
import os
from urllib.parse import urlsplit

import httpx

from assistant_app.models import digest


def configuration():
    method = os.getenv("TASK_DESK_RETRIEVAL", "lexical")
    if method not in ("lexical", "hybrid"):
        raise ValueError("TASK_DESK_RETRIEVAL 只允许 lexical/hybrid")
    base = os.getenv("TASK_DESK_EMBEDDING_BASE_URL", "").rstrip("/")
    model = os.getenv("TASK_DESK_EMBEDDING_MODEL", "")
    if method == "hybrid":
        parsed = urlsplit(base)
        if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment or not model:
            raise ValueError("hybrid 需要明确配置 embedding base URL 和模型；URL 不得含凭据/查询")
    return {"method": method, "model": model or None, "version": digest({"base_url": base, "model": model}) if base and model else None}


def embed(texts):
    config = configuration()
    if config["method"] != "hybrid":
        raise ValueError("embedding_not_configured")
    key = os.getenv("TASK_DESK_EMBEDDING_KEY", "")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    result = []
    with httpx.Client(timeout=15, follow_redirects=False, trust_env=False) as client:
        for start in range(0, len(texts), 32):
            batch = texts[start:start + 32]
            response = client.post(os.environ["TASK_DESK_EMBEDDING_BASE_URL"].rstrip("/") + "/embeddings",
                                   headers=headers, json={"model": config["model"], "input": batch})
            if response.status_code != 200:
                raise ValueError(f"embedding_http_{response.status_code}")
            data = sorted(response.json()["data"], key=lambda item: item["index"])
            if [d["index"] for d in data] != list(range(len(batch))):
                raise ValueError("embedding_response_indices_invalid")
            for item in data:
                vector = item["embedding"]
                if not isinstance(vector, list) or not 1 <= len(vector) <= 8192 or any(not isinstance(v, (int, float)) or not math.isfinite(v) for v in vector) or not any(vector):
                    raise ValueError("embedding_response_vector_invalid")
                result.append(vector)
    if len({len(v) for v in result}) > 1:
        raise ValueError("embedding_dimensions_inconsistent")
    return result


def cosine(left, right):
    if len(left) != len(right):
        raise ValueError("embedding_dimensions_changed_reimport_required")
    return sum(a * b for a, b in zip(left, right)) / math.sqrt(sum(a*a for a in left) * sum(b*b for b in right))
