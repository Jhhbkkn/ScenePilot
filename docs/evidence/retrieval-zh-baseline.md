# 中文检索质量实测

模型：`text-embedding-nomic-embed-text-v1.5`；维度 768；语料 26 份 / 26 块；查询 72 条，其中有答案 64 条。

数据集指纹：`49da87e9fbea4465067300f8d28bc943e0dbb8cc26c2cd850f2f2e9baa24a9a5`。标注在编码前固定；来源为开发助手编写的公开合成样例，并非用户人工或独立专家双标。

| 方法 | Hit@1 | Recall@3 | Recall@5 | MRR@5 | nDCG@5 | 无答案返回候选 |
|---|---:|---:|---:|---:|---:|---:|
| lexical | 82.81% | 89.06% | 95.31% | 0.8781 | 0.8876 | 50.00% |
| vector_raw | 37.50% | 46.88% | 56.25% | 0.4430 | 0.4663 | 100.00% |
| hybrid_raw | 76.56% | 91.41% | 94.53% | 0.8464 | 0.8623 | 100.00% |
| vector_prefixed | 37.50% | 50.78% | 59.38% | 0.4560 | 0.4803 | 100.00% |
| hybrid_prefixed | 76.56% | 91.41% | 94.53% | 0.8448 | 0.8596 | 100.00% |

## 口径与边界

Recall 分母为 grade>0 的标注来源数；MRR 为前5条中首个相关来源的倒数排名；nDCG 用 2^grade−1 增益。多证据问题不能只找回一份就算完整召回。无答案返回候选比例单独计算，不代表最终回答幻觉率。

无答案查询也可能检索到有用的能力边界说明，返回候选不等于候选全部错误；但 FOUND 不能作为语料已经包含所求事实的证明。

lexical 与 hybrid_raw 使用当前产品排序核；纯向量是消融对照。prefixed 仅增加模型卡推荐的查询/文档前缀，不改变默认产品配置。阈值沿用现有0.3，未用测试标注调参。

真实向量经 LM Studio 批量编码后缓存供五种排序共享，不使用模拟向量。排序耗时不含编码/网络；完整批量耗时见 JSON。引用的原文、版本、位置已逐条核对。

此结果只描述26份短合成资料上的项目回归。未测试长文档切块、生产语料规模、跨领域泛化或完整问答质量。

## 分类与失败样例

### lexical

| 查询类别 | 数量 | Hit@1 | Recall@5 | nDCG@5 |
|---|---:|---:|---:|---:|
| direct | 20 | 95.00% | 100.00% | 0.9715 |
| paraphrase | 20 | 60.00% | 85.00% | 0.7355 |
| constraints | 20 | 90.00% | 100.00% | 0.9447 |
| multi_evidence | 4 | 100.00% | 100.00% | 0.9425 |

前5条未完整召回的查询：Q011、Q029、Q032

### vector_raw

| 查询类别 | 数量 | Hit@1 | Recall@5 | nDCG@5 |
|---|---:|---:|---:|---:|
| direct | 20 | 85.00% | 90.00% | 0.8750 |
| paraphrase | 20 | 0.00% | 25.00% | 0.1168 |
| constraints | 20 | 30.00% | 60.00% | 0.4505 |
| multi_evidence | 4 | 25.00% | 25.00% | 0.2500 |

前5条未完整召回的查询：Q001、Q002、Q003、Q005、Q006、Q014、Q015、Q018、Q020、Q026、Q029、Q032、Q034、Q035、Q038、Q041、Q044、Q047、Q048、Q050、Q051、Q053、Q054、Q059、Q060、Q061、Q062、Q063、Q064

### hybrid_raw

| 查询类别 | 数量 | Hit@1 | Recall@5 | nDCG@5 |
|---|---:|---:|---:|---:|
| direct | 20 | 95.00% | 100.00% | 0.9815 |
| paraphrase | 20 | 45.00% | 85.00% | 0.6758 |
| constraints | 20 | 85.00% | 97.50% | 0.9019 |
| multi_evidence | 4 | 100.00% | 100.00% | 1.0000 |

前5条未完整召回的查询：Q006、Q032、Q041、Q059

### vector_prefixed

| 查询类别 | 数量 | Hit@1 | Recall@5 | nDCG@5 |
|---|---:|---:|---:|---:|
| direct | 20 | 85.00% | 90.00% | 0.8815 |
| paraphrase | 20 | 5.00% | 30.00% | 0.1633 |
| constraints | 20 | 25.00% | 62.50% | 0.4328 |
| multi_evidence | 4 | 25.00% | 37.50% | 0.2959 |

前5条未完整召回的查询：Q001、Q002、Q003、Q005、Q006、Q014、Q015、Q018、Q020、Q023、Q026、Q029、Q032、Q034、Q035、Q038、Q041、Q047、Q048、Q051、Q053、Q054、Q059、Q060、Q061、Q062、Q063、Q064

### hybrid_prefixed

| 查询类别 | 数量 | Hit@1 | Recall@5 | nDCG@5 |
|---|---:|---:|---:|---:|
| direct | 20 | 95.00% | 100.00% | 0.9750 |
| paraphrase | 20 | 45.00% | 85.00% | 0.6714 |
| constraints | 20 | 85.00% | 97.50% | 0.9084 |
| multi_evidence | 4 | 100.00% | 100.00% | 0.9799 |

前5条未完整召回的查询：Q006、Q032、Q041、Q059

## 复现

```powershell
.\.venv-workbench\Scripts\python.exe -X utf8 -m assistant_app retrieval-eval --output docs/evidence/retrieval-zh-baseline.json
```

输入与独立标注见 [测试集](../../eval/retrieval_zh/README.md)，逐查询排名与指标见 [JSON报告](retrieval-zh-baseline.json)。

指标参考：[Sentence Transformers IR evaluator](https://sbert.net/docs/package_reference/sentence_transformer/evaluation.html)。前缀参考：[Nomic 模型卡](https://huggingface.co/nomic-ai/nomic-embed-text-v1.5)。
