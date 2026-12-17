# 使用 LM Studio 本地模型

项目默认读取 `fastagent.lmstudio.config.yaml`，使用 `http://127.0.0.1:1234/v1` 的 `qwen/qwen3.5-9b`。原云端配置保留在 `fastagent.config.yaml`。不修改虚拟环境中的上游库。

## 启动

先在 LM Studio 加载 Qwen 模型，开启 Developer 页的本地服务器，或使用：

```powershell
& "$env:USERPROFILE\.lmstudio\bin\lms.exe" server start --port 1234 --bind 127.0.0.1
```

分别在两个终端启动场景服务和工作台：

```powershell
.\.venv-workbench\Scripts\python.exe -X utf8 -m assistant_app --data var/simulator simulator
.\.venv-workbench\Scripts\python.exe -X utf8 -m assistant_app --data var/workbench serve
```

打开 <http://127.0.0.1:8765/>，选择“模型规划 · fast-agent”。场景任务先展示本次计划，点击确认后自动执行，问题单仍需单独确认。离线演示不会调用模型。

命令行实跑（明确批准本次隔离仿真）：

```powershell
.\.venv-workbench\Scripts\python.exe -X utf8 -m assistant_app --data var/local-demo scene-demo --mode model --approve
.\.venv-workbench\Scripts\python.exe -X utf8 -m assistant_app --data var/local-eval scene-eval --mode model
```

第二条会逐个调用本地模型运行公开合成场景集，报告保存在相应数据目录的 reports 下。业务规则时序使用仿真时钟，不代表设备响应时延。完整 trace 记录模型选择、工具请求、回执和诊断。

## 已处理的兼容问题

- 本机接口支持 JSON Schema，不接受 `response_format.type=json_object`；本地配置使用阶段动作的 JSON Schema。
- Qwen 推理输出可能耗尽动作 JSON 的生成预算；本机已验证 `reasoning_effort: none`，不依赖无效的 `chat_template_kwargs.enable_thinking`。
- 默认动作输出上限为 1024 tokens；当前模型上下文为 8192。运行时传递结构化状态、关键否定证据和有限最近步骤，避免整段历史重复堆叠。
- fast-agent 会合并父目录 secrets 文件；本地配置会覆盖 generic 凭据为本地占位值，避免向本地服务转发云端密钥。如 LM Studio 开启鉴权，设置 `SCENEPILOT_LMSTUDIO_TOKEN`。
- 场景执行、授权、幂等与结果核验由应用代码控制；模型参数出错会得到有界反馈，不能绕过授权。

## 切回云端

```powershell
$env:TASK_DESK_MODEL_CONFIG=(Resolve-Path fastagent.config.yaml).Path
# 然后重启工作台，或运行同样的 CLI 命令
```

修改配置后重启工作台；已有任务保存的是创建时的能力与资料快照。模型配置标识保存在评测报告中。不要把 secrets 文件提交仓库。

## 可选本地向量检索

本机还安装了 `text-embedding-nomic-embed-text-v1.5`，已验证 `/v1/embeddings` 返回 768 维向量。启用时，在启动工作台的终端设置：

```powershell
$env:TASK_DESK_RETRIEVAL='hybrid'
$env:TASK_DESK_EMBEDDING_BASE_URL='http://127.0.0.1:1234/v1'
$env:TASK_DESK_EMBEDDING_MODEL='text-embedding-nomic-embed-text-v1.5'
```

然后重新导入资料生成向量。默认关键词检索继续可用。[中文检索质量实测](RETRIEVAL_EVALUATION.md)已使用26份自建语料、72条中文查询对比五种方法：当前 Nomic 纯向量 Recall@5 为56.25%，关键词为95.31%，当前混合为94.53%；加推荐前缀的纯向量为59.38%。因此不将混合或纯向量设为默认。已有资料是否含向量、实际检索方式与降级原因以工具结果为准。

容器已移出开发验收范围。如自行使用可选容器配置，需另行处理容器到宿主机 LM Studio 的网络连接；容器内 127.0.0.1 不能当作宿主机。

接口依据：[LM Studio OpenAI 兼容接口](https://lmstudio.ai/docs/developer/openai-compat)。
