"""Frozen, independently labelled Chinese retrieval measurement; no LLM judge or synthetic vectors."""
from __future__ import annotations

import copy
import json
import math
import os
import statistics
import tempfile
import time
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path

import httpx

from assistant_app import embeddings
from assistant_app.assets import Assets
from assistant_app.config import ROOT
from assistant_app.models import digest, now
from assistant_app.store import Store


def score_ranking(ranking, relevance):
    """Ranking IDs must be unique; recall uses all grade>0 sources, nDCG uses 2**grade-1."""
    if len(ranking) != len(set(ranking)):
        raise ValueError("duplicate_ranked_source")
    relevant = {id for id, grade in relevance.items() if grade > 0}
    if not relevant:
        return {"has_candidates": bool(ranking)}
    scores = {}
    for k in (1, 3, 5):
        hits = len(set(ranking[:k]) & relevant)
        scores[f"hit@{k}"] = int(hits > 0)
        scores[f"recall@{k}"] = hits / len(relevant)
    scores["mrr@5"] = next((1/rank for rank,id in enumerate(ranking[:5],1) if id in relevant),0)
    dcg = sum((2**relevance.get(id,0)-1)/math.log2(rank+1) for rank,id in enumerate(ranking[:5],1))
    ideal = sum((2**grade-1)/math.log2(rank+1) for rank,grade in enumerate(sorted(relevance.values(),reverse=True)[:5],1))
    scores["ndcg@5"] = dcg/ideal
    return scores


def summarize(rows):
    answerable = [r for r in rows if r["relevance"]]
    negatives = [r for r in rows if not r["relevance"]]
    result = {"queries":len(rows), "answerable":len(answerable), "unanswerable":len(negatives)}
    for metric in ("hit@1","hit@3","hit@5","recall@1","recall@3","recall@5","mrr@5","ndcg@5"):
        result[metric] = round(statistics.mean(r["metrics"][metric] for r in answerable),6) if answerable else None
    result["unanswerable_candidate_rate"] = round(sum(bool(r["ranking"]) for r in negatives)/len(negatives),6) if negatives else None
    return result


def load_dataset(folder):
    corpus = json.loads((folder/"corpus.json").read_text(encoding="utf-8"))
    queries = json.loads((folder/"queries.json").read_text(encoding="utf-8"))
    labels = json.loads((folder/"qrels.json").read_text(encoding="utf-8"))
    ids, qids = {d["id"] for d in corpus}, {q["id"] for q in queries}
    if len(ids) != len(corpus) or len(qids) != len(queries) or qids != set(labels):
        raise ValueError("dataset_ids_or_label_coverage_invalid")
    for q in queries:
        relevance = labels[q["id"]]
        if set(relevance)-ids or any(type(g) is not int or g not in (1,2) for g in relevance.values()):
            raise ValueError("invalid_relevance_label")
        if (q["category"] == "unanswerable") != (not relevance):
            raise ValueError("unanswerable_label_mismatch")
    return corpus,queries,labels


@contextmanager
def local_configuration(base_url,model):
    values = {"TASK_DESK_RETRIEVAL":"hybrid", "TASK_DESK_EMBEDDING_BASE_URL":base_url,
              "TASK_DESK_EMBEDDING_MODEL":model}
    original = {k:os.environ.get(k) for k in values}
    os.environ.update(values)
    try:
        embeddings.configuration() # validates the operator-supplied endpoint
        yield
    finally:
        for k,v in original.items():
            if v is None:
                os.environ.pop(k,None)
            else:
                os.environ[k] = v


def run_benchmark(base_url,model,folder=None):
    folder = Path(folder or ROOT/"eval"/"retrieval_zh")
    corpus,queries,labels = load_dataset(folder)
    data_hash = digest({"corpus":corpus,"queries":queries,"qrels":labels})
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="scenepilot-zh-retrieval-") as temp, local_configuration(base_url,model):
        root = Path(temp)
        service = Assets(Store(root/"eval.sqlite3"),root/"assets")
        os.environ["TASK_DESK_RETRIEVAL"] = "lexical"
        assets,source_ids = [],{}
        for doc in corpus:
            asset = service.import_file("eval",doc["id"]+".md",doc["text"].encode("utf-8"))
            if asset["status"] != "ready" or len(asset["chunks"]) != 1:
                raise ValueError("benchmark_v1_requires_one_valid_chunk_per_source")
            # Stable, content-independent hash order prevents random UUID tie-break changes.
            asset["id"] = "asset_"+digest(doc["id"])[:20]
            asset["chunks"][0]["id"] = asset["id"]+":1"
            source_ids[asset["id"]] = doc["id"]
            assets.append(asset)
        os.environ["TASK_DESK_RETRIEVAL"] = "hybrid"
        timings = {}
        def encode(name,texts):
            before = time.monotonic()
            values = embeddings.embed(texts)
            timings[name] = {"texts":len(texts),"http_batches":math.ceil(len(texts)/32),
                             "total_ms":round((time.monotonic()-before)*1000,3)}
            return values
        documents = [a["chunks"][0]["text"] for a in assets]
        texts = [q["query"] for q in queries]
        raw_docs = encode("raw_documents",documents)
        raw_queries = encode("raw_queries",texts)
        prefixed_docs = encode("prefixed_documents",["search_document: "+x for x in documents])
        prefixed_queries = encode("prefixed_queries",["search_query: "+x for x in texts])
        dimensions = {len(v) for batch in (raw_docs,raw_queries,prefixed_docs,prefixed_queries) for v in batch}
        if len(dimensions) != 1:
            raise ValueError("benchmark_embedding_dimensions_changed")
        serving_model = None
        if base_url.rstrip("/").endswith("/v1"):
            try:
                headers = {"Authorization":"Bearer "+os.environ["TASK_DESK_EMBEDDING_KEY"]} if os.getenv("TASK_DESK_EMBEDDING_KEY") else {}
                response = httpx.get(base_url.rstrip("/")[:-3]+"/api/v1/models",headers=headers,timeout=3,trust_env=False)
                response.raise_for_status()
                entry = next((m for m in response.json().get("models",[]) if m.get("key")==model),None)
                if entry:
                    serving_model = {k:entry.get(k) for k in ("key","architecture","quantization","size_bytes","selected_variant","max_context_length")}
            except (httpx.HTTPError,ValueError):
                pass # Model metadata is optional; embedding failure is never swallowed.
        variants = {"lexical":(None,None,False), "vector_raw":(raw_docs,raw_queries,True),
                    "hybrid_raw":(raw_docs,raw_queries,False), "vector_prefixed":(prefixed_docs,prefixed_queries,True),
                    "hybrid_prefixed":(prefixed_docs,prefixed_queries,False)}
        results = {}
        for method,(doc_vectors,query_vectors,vector_only) in variants.items():
            snapshots = copy.deepcopy(assets)
            if doc_vectors is not None:
                for asset,vector in zip(snapshots,doc_vectors):
                    asset["vectors"] = [vector]
            rows,latencies = [],[]
            for i,q in enumerate(queries):
                before = time.perf_counter()
                # The ranking kernel receives no reference labels or query category.
                citations,warning = Assets.rank(snapshots,q["query"],5,query_vectors[i] if query_vectors else None,
                                                vector_only=vector_only)
                latencies.append((time.perf_counter()-before)*1000)
                if warning:
                    raise ValueError("benchmark_must_not_silently_fallback:"+warning)
                by_id = {a["id"]:a for a in snapshots}
                for c in citations:
                    original = by_id[c["asset_id"]]
                    if c["quote"] != original["chunks"][0]["text"] or c["version"] != original["version"] or c["location"] != original["chunks"][0]["location"]:
                        raise ValueError("citation_integrity_failure")
                ranking = [source_ids[c["asset_id"]] for c in citations]
                rows.append({"id":q["id"],"query":q["query"],"category":q["category"],"relevance":labels[q["id"]],
                             "ranking":ranking,"scores":[c["score"] for c in citations],"metrics":score_ranking(ranking,labels[q["id"]])})
            groups = defaultdict(list)
            for r in rows:
                groups[r["category"]].append(r)
            ordered = sorted(latencies)
            results[method] = {"summary":summarize(rows),"by_category":{k:summarize(v) for k,v in groups.items()},
                "rank_only_latency_ms":{"p50":round(statistics.median(latencies),3),"p95":round(ordered[math.ceil(.95*len(ordered))-1],3)},
                "failures":[r["id"] for r in rows if r["relevance"] and r["metrics"]["recall@5"]<1],"rows":rows}
        checks = []
        live_assets = copy.deepcopy(assets)
        for asset,vector in zip(live_assets,raw_docs):
            asset["vectors"] = [vector]
            asset["embedding"] = {**embeddings.configuration(),"status":"ready"}
        for method in ("lexical","hybrid_raw"):
            os.environ["TASK_DESK_RETRIEVAL"] = "lexical" if method=="lexical" else "hybrid"
            for i in (3,13,44): # fixed direct / paraphrase / scope queries; not chosen by score
                q = queries[i]
                before = time.monotonic()
                actual = service.search(live_assets,q["query"],5)
                ids = [source_ids[c["asset_id"]] for c in actual["citations"]]
                expected = results[method]["rows"][i]["ranking"]
                if actual["warning"] or ids != expected or actual["method"] != ("lexical" if method=="lexical" else "hybrid"):
                    raise ValueError("live_search_does_not_match_shared_kernel:"+q["id"])
                checks.append({"method":method,"query_id":q["id"],"ranking_matches":True,"elapsed_ms":round((time.monotonic()-before)*1000,3)})
        return {"schema_version":1,"status":"completed","created_at":now(),"dataset_version":data_hash,
                "code_version":digest({p.name:p.read_text(encoding="utf-8") for p in [Path(__file__),ROOT/"assistant_app"/"assets.py",ROOT/"assistant_app"/"embeddings.py"]}),
                "model":model,"serving_model":serving_model,"endpoint":base_url,"dimensions":dimensions.pop(),"corpus_sources":len(corpus),"corpus_chunks":len(assets),
                "embedding_fingerprints":{k:digest(v) for k,v in {"raw_documents":raw_docs,"raw_queries":raw_queries,"prefixed_documents":prefixed_docs,"prefixed_queries":prefixed_queries}.items()},
                "queries":len(queries),"answerable":sum(bool(v) for v in labels.values()),"label_author":"development_assistant; frozen before measurement; not expert double annotation",
                "candidate_policy":"lexical score>0; vector component=max(0,cosine-0.3); hybrid=sum; top5; no threshold tuning",
                "current_runtime":"lexical default; hybrid_raw optional; prefixed variants are experiments only",
                "embedding_timings":timings,"duration_ms":round((time.monotonic()-started)*1000),"citation_integrity":"passed",
                "live_search_checks":checks,
                "timing_note":"Batched real HTTP embedding timings; rank-only p50/p95 excludes network and encoding, not end-to-end serving latency.",
                "limitations":["Public synthetic single-chunk corpus, not enterprise retrieval accuracy.","No production answer generation or hallucination-rate measurement.","Nomic v1.5 primarily targets English; Chinese outcomes must be measured.","No model/weight/threshold selection on these labels."],"methods":results}


def markdown_report(report,report_link="evidence/retrieval-zh-baseline.json",dataset_link="../eval/retrieval_zh/README.md"):
    lines = ["# 中文检索质量实测",f"模型：`{report['model']}`；维度 {report['dimensions']}；语料 {report['corpus_sources']} 份 / {report['corpus_chunks']} 块；查询 {report['queries']} 条，其中有答案 {report['answerable']} 条。",
             f"数据集指纹：`{report['dataset_version']}`。标注在编码前固定；来源为开发助手编写的公开合成样例，并非用户人工或独立专家双标。",
             ]
    table = ["| 方法 | Hit@1 | Recall@3 | Recall@5 | MRR@5 | nDCG@5 | 无答案返回候选 |","|---|---:|---:|---:|---:|---:|---:|"]
    for name,result in report["methods"].items():
        s = result["summary"]
        vals = [f"{s[m]*100:.2f}%" if m not in ("mrr@5","ndcg@5") else f"{s[m]:.4f}" for m in ("hit@1","recall@3","recall@5","mrr@5","ndcg@5","unanswerable_candidate_rate")]
        table.append("| "+name+" | "+" | ".join(vals)+" |")
    lines.append("\n".join(table))
    lines += ["## 口径与边界","Recall 分母为 grade>0 的标注来源数；MRR 为前5条中首个相关来源的倒数排名；nDCG 用 2^grade−1 增益。多证据问题不能只找回一份就算完整召回。无答案返回候选比例单独计算，不代表最终回答幻觉率。",
              "无答案查询也可能检索到有用的能力边界说明，返回候选不等于候选全部错误；但 FOUND 不能作为语料已经包含所求事实的证明。",
              "lexical 与 hybrid_raw 使用当前产品排序核；纯向量是消融对照。prefixed 仅增加模型卡推荐的查询/文档前缀，不改变默认产品配置。阈值沿用现有0.3，未用测试标注调参。",
              "真实向量经 LM Studio 批量编码后缓存供五种排序共享，不使用模拟向量。排序耗时不含编码/网络；完整批量耗时见 JSON。引用的原文、版本、位置已逐条核对。",
              "此结果只描述26份短合成资料上的项目回归。未测试长文档切块、生产语料规模、跨领域泛化或完整问答质量。",
              "## 分类与失败样例"]
    for name,result in report["methods"].items():
        lines.append(f"### {name}")
        table = ["| 查询类别 | 数量 | Hit@1 | Recall@5 | nDCG@5 |","|---|---:|---:|---:|---:|"]
        for category,s in result["by_category"].items():
            if s["answerable"]:
                table.append(f"| {category} | {s['queries']} | {s['hit@1']*100:.2f}% | {s['recall@5']*100:.2f}% | {s['ndcg@5']:.4f} |")
        lines.append("\n".join(table))
        lines.append("前5条未完整召回的查询："+("、".join(result["failures"]) or "无"))
    lines += ["## 复现", "```powershell\n.\\.venv-workbench\\Scripts\\python.exe -X utf8 -m assistant_app retrieval-eval --output docs/evidence/retrieval-zh-baseline.json\n```",
              f"输入与独立标注见 [测试集]({dataset_link})，逐查询排名与指标见 [JSON报告]({report_link})。",
              "指标参考：[Sentence Transformers IR evaluator](https://sbert.net/docs/package_reference/sentence_transformer/evaluation.html)。前缀参考：[Nomic 模型卡](https://huggingface.co/nomic-ai/nomic-embed-text-v1.5)。"]
    return "\n\n".join(lines)+"\n"
