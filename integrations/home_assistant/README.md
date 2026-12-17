# Home Assistant Assist 独立测试环境

ScenePilot 通过 Home Assistant 的 Conversation API 测试外部助手，独立读取 HA 状态和 WebSocket 事件。首版是文本与软件实体集成测试；不覆盖唤醒、ASR/TTS 或实物效果。直接 Conversation API 不包含完整 Assist 流水线的 sentence triggers。

## 被测对象

- `conversation.home_assistant`：Home Assistant 原生规则 Conversation Agent。
- `scenepilot_qwen`：本项目独立部署在 HA 内的自定义 Conversation Agent，使用 LM Studio 的 Qwen 和受限灯光工具。它不是 HA 官方 OpenAI 集成，也不是未经改造的第三方大模型助手。
- `scenepilot_fixture`：真实 HA LightEntity 软件实体，支持实际 HA action 分派、亮度、状态事件和可控故障；没有连接物理灯。

固定参考版本为 Home Assistant **2025.8.0 / Linux Python 3.13**。使用 `requirements-ha.txt` 固定兼容的 `pycares==4.9.0`；aiodns 3.5.0 与 pycares 5 不兼容，参见 [上游问题](https://github.com/aio-libs/aiodns/issues/214)。HA 与 ScenePilot 使用独立的 Python 环境。Windows 本轮采用已有 WSL Ubuntu；这是本地开发测试路径，HA 官方 Windows 安装文档提供的是 HA OS 虚拟机路径。

## 已部署环境的启动

```powershell
.\.venv-workbench\Scripts\python.exe integrations/home_assistant/start_lab.py
```

启动器复用已有服务或在后台启动 HA、本机模型桥和 ScenePilot，日志放 D 盘。打开 `http://127.0.0.1:8767` 的“评测与回归”。已有实例不要再次运行初始化脚本。当前验收结果见 [实测记录](../../docs/HA_ASSIST_VALIDATION.md)。

## 准备独立实例

在 Linux/WSL 中安装到新的隔离环境（示例路径仅用于本项目实验实例）：

```bash
export UV_CACHE_DIR=/mnt/d/job/scenepilot-ha/cache/uv
export UV_PYTHON_INSTALL_DIR=/mnt/d/job/scenepilot-ha/python
export PIP_CACHE_DIR=/mnt/d/job/scenepilot-ha/cache/pip
export XDG_CACHE_HOME=/mnt/d/job/scenepilot-ha/cache
export TMPDIR=/mnt/d/job/scenepilot-ha/tmp
export CARGO_HOME=/mnt/d/job/scenepilot-ha/cache/cargo
export RUSTUP_HOME=/mnt/d/job/scenepilot-ha/cache/rustup
/mnt/d/job/scenepilot-ha/bin/uv venv /mnt/d/job/scenepilot-ha/venv --python 3.13.18
/mnt/d/job/scenepilot-ha/bin/uv pip sync --python /mnt/d/job/scenepilot-ha/venv/bin/python /mnt/d/job/fast-agent/integrations/home_assistant/requirements-ha.lock --link-mode copy
python3 /mnt/d/job/fast-agent/integrations/home_assistant/prepare_lab.py \
  --config /mnt/d/job/scenepilot-ha/config --lm-studio-url http://127.0.0.1:1235/v1
/mnt/d/job/scenepilot-ha/venv/bin/hass -c /mnt/d/job/scenepilot-ha/config --skip-pip
```

`prepare_lab.py` 拒绝覆盖已有 `configuration.yaml`。安装依赖需要网络；本轮完整依赖已冻结在 `requirements-ha.lock`，启动时通过 `--skip-pip` 使用已安装组合。HA 前端属于该版本必需集成，已纳入独立依赖文件；可在 HA 中查看软件灯状态，在 ScenePilot 中查看测试与回归。

LM Studio 只监听 Windows `127.0.0.1:1234` 时，在 WSL 的独立 HA 环境运行本机进程桥：

```bash
/mnt/d/job/scenepilot-ha/venv/bin/python /mnt/d/job/fast-agent/integrations/home_assistant/lm_studio_wsl_relay.py
```

它仅监听 WSL 的 `127.0.0.1:1235`，通过 Windows 项目 Python 的 stdin/stdout 调用本机 LM Studio；不需要改模型服务监听地址或防火墙。HA 的 `lm_studio_url` 配为 `http://127.0.0.1:1235/v1`。已可从 WSL 访问 LM Studio 时可直接使用其地址。

用户要求所有本轮下载、缓存、Python、HA 环境与运行数据放 D 盘。安装和启动前设置 `UV_CACHE_DIR=/mnt/d/job/scenepilot-ha/cache/uv`、`UV_PYTHON_INSTALL_DIR=/mnt/d/job/scenepilot-ha/python`、`PIP_CACHE_DIR=/mnt/d/job/scenepilot-ha/cache/pip`、`TMPDIR=/mnt/d/job/scenepilot-ha/tmp`；`uv` 二进制位于 `/mnt/d/job/scenepilot-ha/bin/uv`。不要使用 WSL 默认的 `/root` 下载与缓存目录。

只对未初始化的专用实例运行：

```powershell
.\.venv-workbench\Scripts\python.exe integrations/home_assistant/provision_lab.py
```

该脚本创建本地测试用户、测试令牌、区域与实体别名；凭据保存在被 Git 忽略的 `var/ha-target.local.json`，不会输出令牌。已初始化实例须自行提供测试凭据，脚本不会接管。

## 运行真实评测

Web 服务使用同一数据目录时通过页面执行；独立 CLI 使用另一目录（外部 HA 目标仍会互斥）。在同一个 PowerShell 会话中加载本地凭据后运行：

```powershell
$haLab = Get-Content var/ha-target.local.json -Raw | ConvertFrom-Json
$env:HA_ASSIST_URL = $haLab.url
$env:HA_ASSIST_TOKEN = $haLab.token
.\.venv-workbench\Scripts\python.exe -m assistant_app --data var/ha-cli ha-eval --mode rule --approve
.\.venv-workbench\Scripts\python.exe -m assistant_app --data var/ha-cli ha-eval --mode model --approve
```

同样的环境变量可用于启动 Web 服务。在“评测与回归”选择 HA 数据集、规则或 Qwen，确认本次测试实体的执行与复位计划后运行。`--approve` 仅授权本批固定软件实体及复位动作。CLI 返回码表示运行是否完成，具体能力失败以报告中的判定分布为准。

## 判定、隔离与回归

- 每例先复位软件实体和故障开关，再核验初态，订阅事件后发出原始指令；新例使用新 conversation_id，多轮使用该例返回的 ID。
- 评分参考不会传给 HA Agent。设备动作由 HA 实际服务执行，测试端不通过 POST `/api/states` 写期望状态。
- PASS/FAIL 为证据完整时的业务判定；请求不确定或事件缺失为 INCONCLUSIVE；环境/鉴权失败另记 INFRA_ERROR。NOT_APPLICABLE 用于预声明不属于规则组的能力，不会静默删除。
- 共享实例串行运行，锁按目标地址跨本仓库的不同数据目录共享。未知请求结果、取消或清理失败会隔离环境并中止后续用例。
- 隔离标记位于 `var/ha-leases/*.quarantine`。恢复前先确认被测请求已经结束，必要时重启专用 HA，再手工复位并核验实体；核验后只删除对应目标的标记。不能通过删标记掩盖未结束的操作。
- 黑盒状态事件不等于内部工具调用。原生规则组只声称外部可见效果；本项目 Qwen 适配器额外发出模型/工具审计事件。状态变化次数不当作工具调用次数。
- HA Bad Case 从评测报告归档，以 origin_run/case_id 保存初态、对话、目标指纹和证据，经人工审核断言后才进入回归。新运行仍从复位环境开始。目标变化会显示版本漂移，不回写旧证据。
- 比较报告固定 HA/夹具/实体/语言/数据集/判定器和被测模型配置，允许明确的 Prompt 版本变化；未知配置或有效用例分母不同不计算通过率差值。ScenePilot 自身模型身份与被测模型身份分别处理。

测试会覆盖实体当前状态；只把专用软件实例配置为 `HA_ASSIST_URL`。本轮不接入现有家庭设备。

## 复现实测观测断流

```powershell
.\.venv-workbench\Scripts\python.exe -m integrations.home_assistant.verify_observation_gap --approve
```

该实验在专用软件实例上关闭观测 WebSocket，保留 HTTP 动作路径，核验“状态打开但证据不完整 → INCONCLUSIVE”，完成后复位。`ha-acceptance` 中已有审核样例属于自动化验收，不能表述为人工标注。
