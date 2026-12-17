import json
import math

import pytest

from assistant_app.assets import Assets
from assistant_app.config import ROOT
from assistant_app.retrieval_evaluation import load_dataset, score_ranking, summarize


def test_ir_metrics_multisource_and_graded_gain():
    result = score_ranking(["irrelevant","direct","partial"],{"direct":2,"partial":1})
    assert result["recall@1"] == 0
    assert result["recall@3"] == 1
    assert result["mrr@5"] == .5
    expected = (3/math.log2(3)+1/math.log2(4))/(3+1/math.log2(3))
    assert result["ndcg@5"] == pytest.approx(expected)
    assert score_ranking(["direct"],{"direct":2,"partial":2})["recall@5"] == .5
    with pytest.raises(ValueError):score_ranking(["direct","direct"],{"direct":2})


def test_no_answer_queries_do_not_inflate_or_reduce_answerable_recall():
    rows = [{"relevance":{"a":2},"ranking":["a"],"metrics":score_ranking(["a"],{"a":2})},
            {"relevance":{},"ranking":["wrong"],"metrics":score_ranking(["wrong"],{})},
            {"relevance":{},"ranking":[],"metrics":score_ranking([],{})}]
    result = summarize(rows)
    assert result["answerable"] == 1 and result["unanswerable"] == 2
    assert result["recall@5"] == 1 and result["unanswerable_candidate_rate"] == .5


def test_shared_ranking_keeps_lexical_default_and_scoped_vector_ablation():
    def source(id,text,vector):
        return {"id":id,"version":1,"name":id+".md","vectors":[vector],"chunks":[{"id":id+":1","text":text,"location":"text/lines:1-1/offset:0"}]}
    assets = [source("a","alpha",[1.,0.]),source("b","beta",[0.,1.])]
    lexical,_ = Assets.rank(assets,"alpha",5)
    hybrid,_ = Assets.rank(assets,"alpha",5,[0.,1.])
    vector,_ = Assets.rank(assets,"alpha",5,[0.,1.],vector_only=True)
    scoped,_ = Assets.rank(assets,"alpha",5,[0.,1.],eligible_ids={"a"},vector_only=True)
    assert [r["asset_id"] for r in lexical] == ["a"]
    assert [r["asset_id"] for r in hybrid] == ["a","b"]
    assert [r["asset_id"] for r in vector] == ["b"]
    assert not scoped


def test_frozen_dataset_complete_and_invalid_labels_rejected(tmp_path):
    folder = ROOT/"eval"/"retrieval_zh"
    corpus,queries,qrels = load_dataset(folder)
    assert len(corpus)==26 and len(queries)==72
    assert sum(bool(r) for r in qrels.values())==64
    for name in ("corpus.json","queries.json","qrels.json"):
        (tmp_path/name).write_bytes((folder/name).read_bytes())
    qrels["Q001"]={"nonexistent":2}
    (tmp_path/"qrels.json").write_text(json.dumps(qrels),encoding="utf-8")
    with pytest.raises(ValueError):load_dataset(tmp_path)
