# 数字生命 · 大脑后端（brain/）

> 给桌宠 / 壁纸世界用的「大脑」：**默认填云端 API Key，也支持内置下载本地大模型离线跑，什么都不配时自动回退零 Key 台词桥，不会哑巴。**

## 三种模式

| 模式 | 怎么工作 | 什么时候用 |
|---|---|---|
| `api`（默认） | 任意 **OpenAI 兼容**接口：`base_url + api_key + model` | **默认推荐**：不用装模型、不用显卡，填 Key 就能聊；DeepSeek / 通义 / 智谱 / Kimi / 火山方舟 / 自定义都行 |
| `local`（可选） | 本机 **Ollama** 跑中文开源模型（`qwen3.5:9b` 等），完全离线 | 想零调用费 / 断网也能用 / 不想把对话发云端；**先过配置检测，够格才允许下载** |
| `script`（兜底） | 读 `digital-life/v0.1/bridge/script.json` 台词脚本，不调任何模型 | 零 Key 兜底：没填 Key、接口挂了、模型没下好时自动用它，桌宠照样回话 |

统一返回：`{"reply": 气泡台词, "mood": calm|happy|curious|shy|sleepy|playful|sad, "action": idle|talk|happy|sleep|walk|surprised, "source": api|local|script, "latency_ms": n}`；失败回退时多一个 `warning` 字段说明原因。

## 文件

| 文件 | 作用 |
|---|---|
| `brain.py` | 大脑主程序 + CLI（status / set api / set local / set script / test / chat / serve / download） |
| `brain_server.py` | 本地 HTTP 服务（默认 `127.0.0.1:8765`），给壁纸世界 / 前端调 `POST /reply` |
| `detect_env.py` | 只读硬件/环境检测：内存、显卡、磁盘、Ollama；算出本机档位与每个模型能不能跑 |
| `model_download.py` | 快速下载器：配置门槛 → 测速选源 → 多线程分片 → 断点续传 → 进度条 → sha256 校验 → 导入 Ollama |
| `models_catalog.json` | 精选中文模型目录（7 个，2026-12-22 实测存在于 Ollama registry + ModelScope） |
| `net_util.py` | 强制 IPv4 的小补丁：这台机器到 CDN 的某条 IPv6 记录不通，Python 每个请求会白等约 20 秒，curl 有 Happy Eyeballs 所以没事 |
| `brain_config.json` / `brain_config.example.json` | 配置文件（Key 只存在本地这个文件；也可用环境变量 `DLIFE_API_KEY` 覆盖，不写任何日志） |
| `test_brain.py` | 自测 37 项：解析、三种模式（含 mock 服务）、配置门槛、HTTP 服务、真实 5MB 文件多线程下载+校验、dry-run |

## 快速开始

### A. 默认：填 API Key（云端）

```bash
cd 账号运营全链路/digital-life/brain

# 预设（模型名以各家控制台为准，可用 --model 覆盖）
python brain.py set api --preset deepseek --key sk-xxx
python brain.py set api --preset dashscope --key sk-xxx            # 通义：qwen-plus
python brain.py set api --preset zhipu --key sk-xxx                # 智谱：glm-4-flash
python brain.py set api --preset moonshot --key sk-xxx             # Kimi：moonshot-v1-8k
python brain.py set api --preset ark --key xxx --model ep-xxxx     # 火山方舟：填接入点/模型 ID
python brain.py set api --base-url https://xxx/v1 --key sk-xxx --model xxx   # 任意兼容接口

python brain.py status      # 看就绪情况
python brain.py test        # 发三句测试话
python brain.py chat "今天好累"
```

- `-api.api_key` 也可以不写进文件，改用环境变量 `DLIFE_API_KEY`（优先于文件）。
- 没填 Key 时不会报错停摆：自动回退 `script` 台词桥，并在 `warning` 里提示去填 Key。
- 少数服务商不认 `response_format`，会自动去掉该参数重试一次。

### B. 可选：本地大模型（离线、零调用费）

```bash
python brain.py detect                      # 1) 看本机档位 + 哪些模型可下载
python model_download.py --list             # 模型清单与本机可行性
python model_download.py qwen3.5:9b --dry-run   # 2) 只测速 + 看计划，不下载
python model_download.py qwen3.5:9b         # 3) 下载 → sha256 → 导入 Ollama（默认清理 GGUF）
python brain.py set local --model dlife-qwen3.5-9b   # 4) 切到本地模式
python brain.py test                        # 5) 验证
```

**配置门槛（“检测到配置足够才允许下载”）**：`detect_env.evaluate_model()` 要求同时满足
① 总内存 ≥ 模型 `min_ram_gb`；② 加速预算（独显显存 / 统一内存按内存一半、上限 32GB）或纯 CPU 内存预算（总内存 − 4GB）≥ `体积×1.10 + 2GB`；③ 磁盘剩余 ≥ `体积×1.25 + 1GB`。
不满足就拒绝下载并推荐更小的模型；`--force` 可强行放行（会打印警告，不推荐）。

### 这台机器（2026-12-22 实测 `detect_env.py`）

- AMD Ryzen AI MAX+ 392（12 核 24 线程）、**RAM 63.1GB**、AMD Radeon(TM) 8060S 核显（统一内存）、硬盘剩余 92.5GB → 档位 **高配**
- 加速预算 27.6GB（统一内存 50% 上限 32GB）｜纯内存预算 59.1GB
- Ollama **已安装 0.33.3**、服务运行中、**已装模型 0 个**（本次没有下载任何模型）
- 目录 7 个模型全部判定可加速；**默认推荐 `qwen3.5:9b`，本机最高可跑 `qwen3.5:27b`**

## 模型目录（`models_catalog.json`）

只收中文能力可靠的开源模型（Qwen 系为主）；体积为 Q4_K_M 量化口径（十进制 GB）；许可/商用条款以模型仓库页为准（多数 Qwen 为 Apache-2.0，商用前请自行核对）。

| 模型 id | 体积 | 档位 | 最低内存 | 说明 / 定位 |
|---|---|---|---|---|
| `qwen3.5:0.8b` | 0.53GB | 超轻 | 8GB | 8GB 老电脑也能跑，只求会接话 |
| `qwen3.5:2b` | 1.28GB | 轻量 | 8GB | 轻薄本；人设丰富度一般 |
| `qwen3.5:4b` | 2.74GB | 轻量 | 8GB（建议 16GB） | 低配机 / 核显首选，回复快 |
| **`qwen3.5:9b`** | 5.68GB | **推荐默认** | 16GB | 中文自然、人设稳、速度质量平衡 |
| `qwen3:8b` | 5.03GB | 稳版备选 | 16GB | 上一代稳版，生态验证充分 |
| `qwen3.5:27b` | 16.74GB | 高配 | 32GB | 32GB 内存 / 18GB+ 显存，更聪明但慢 |
| `qwen3-vl:8b` | 5.03GB | 备选·多模态 | 16GB | 支持看图，为后续「眼睛 / 看屏幕」预留；本模块目前只发文本 |

每个模型都带 `modelscope`（主源）和 `hf_mirror`（备源）的 repo+文件名；运行时会从 ModelScope API 取权威 `Size` 和 `Sha256`。下载 OK 后自动 `ollama create <ollama_name>`（如 `dlife-qwen3.5-9b`）；两个 CDN 源都不可用时回退 `ollama pull <ollama_tag>`。

## 下载器是怎么“快”的（`model_download.py`）

1. **门槛拦截**：先 `detect_env`，配置不够直接拒绝（避免下 17GB 跑不动）。
2. **测速选源**：对 ModelScope 和 hf-mirror 各 Range 拉 4MB 样本计时，选最快；本机实测 `ModelScope 4.34MB/s` vs `hf-mirror 1.56MB/s`（curl 单流拉 8MB 曾达 7.5MB/s；测速带 TLS/首包所以略低）。指定 `--via modelscope|hf-mirror|ollama` 可强制。
3. **多线程分片**：默认 12 线程 × 4MB 分片（`--threads/--chunk-mb`），Range 206 并发写入预分配的 `.part`；服务器不支持 Range 时自动降级单流。
4. **断点续传**：`.part.json` 记录已完成分片，中断后重跑同一命令只补缺的片（`--no-resume` 可重下）；源站签名过期（403）时自动刷新直链重试，单分片最多重试 4 次。
5. **实时进度条**：单行刷新 `[####----] 42.3% 2.40GB/5.68GB 18.6MB/s ETA 03:01 conn 12/12`；非终端每 2 秒一行；`--progress-json` 输出 JSON 行给界面消费。sha256 校验也带进度条。
6. **校验与清理**：sha256 不一致自动清理损坏分片并报错；校验通过改名落地；导入 Ollama 成功后默认删掉 GGUF 与 Modelfile（Ollama 内部已保存权重，避免双份占盘），`--keep-gguf` 可保留。
7. **IP 细节**：内置 `net_util.force_ipv4()`，绕开不可达 IPv6 记录，否则 Python urllib 每个请求多等 ~20 秒（这是实测踩到的坑）。
8. GGUF 暂存默认在 `%LOCALAPPDATA%/dlife/models/<ollama_name>/`（纯 ASCII 路径，避免个别 Ollama 版本中文路径导入失败）；`--models-dir` 可改。

**自测实测**：用 ModelScope 上 5.15MB 的配套文件（非模型权重）跑 `download_fast`：4 线程 × 1MB 分片，1.03s 完成（5.0MB/s），sha256 一致，进度条输出 100.0% + ETA，`.part/.part.json` 清理干净（见 `test_brain.py`）。

## 本地 HTTP 服务（给壁纸世界 / 前端）

```bash
python brain.py serve --port 8765      # 等价于 python brain_server.py
```

| 接口 | 说明 |
|---|---|
| `GET /health` | `{"ok":true,...}` |
| `GET /status` | 当前模式、是否就绪（api_ready / local_model / fallback）、上下文条数 |
| `GET /models` | 本机评估（tier、内存/磁盘、Ollama 已装模型、目录可行性与推荐） |
| `POST /reply` `{"text":"今天好累"}` | → `{"ok":true,"reply":"...","mood":"calm","action":"talk","source":"api","latency_ms":820}` |
| `POST /reset` | 清空短期上下文（内存里最近 8 条消息） |

- 只监听 `127.0.0.1`；CORS 只放行 `file://`（Origin `null`）和 localhost / 127.0.0.1 页面，其他网站的请求 403，避免随便哪个网页都能读你的本地接口。
- 配置修改只走 CLI（`brain.py set ...`），HTTP 接口不提供写 Key 的入口。
- 壁纸页面里调用示例：`fetch('http://127.0.0.1:8765/reply',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:'在干嘛'})}).then(r=>r.json()).then(r=>showBubble(r.reply))`；拿 `r.action / r.mood` 切大肥鱼的动画。

## 配置项（`brain_config.json`）

```jsonc
{
  "mode": "api",                  // api | local | script
  "api": { "preset": "deepseek", "base_url": "https://api.deepseek.com/v1", "api_key": "",
           "model": "deepseek-chat", "temperature": 0.85, "max_tokens": 160, "timeout": 30, "json_mode": "auto" },
  "local": { "base_url": "http://127.0.0.1:11434", "model": "dlife-qwen3.5-9b",
             "temperature": 0.85, "max_tokens": 160, "timeout": 120, "num_ctx": 4096, "keep_alive": "10m" },
  "script": { "path": "../v0.1/bridge/script.json" },
  "fallback_to_script": true,
  "persona": { "name": "大肥鱼", "extra": "" }     // extra 里可追加人设要求
}
```

- 人设提示词内置：短句口语、≤40 字（硬上限 80）、先共情再逗一下、小傲娇贪吃、不提自己是 AI、不假装能联网/看屏幕/操作电脑；模型被要求只输出 JSON（`reply/mood/action`），解析器兼容代码块围栏、思考标签段落、单引号/尾逗号、纯文本兜底、枚举别名（`talking→talk` 等）。
- `api` 模式 `json_mode: auto` 只对 `preset` 为 deepseek/openai 时带 `response_format=json_object`，其余靠提示词 + 解析兜底。

## 与版本连载的关系

- v0.1 出生包仍用 `workbuddy_bridge.py` 读 `bridge/script.json`（零 Key 台词桥），**不变**。
- 这个 `brain/` 是 **v0.2 起可选接入的大脑**：桌宠 / 壁纸世界把“用户输入”交给 `brain.reply()`，拿 `reply/mood/action` 显示气泡与切动作；台词桥继续作为无限兜底。
- 壁纸世界的“AI 自己安排一天”= WorkBuddy 按技能生成 `schedule.json`（零 Key，壁纸本地按时间执行）+ 点她时走 `brain_server /reply`（云端 Key 或本地模型）——两条线互不阻塞。

## 合规与安全

- API Key 只存在本机 `brain_config.json`（或环境变量），不写日志、不贴对话、接口不回显；`status` 只显示脱敏形式。
- 本地模型下载只从 ModelScope / hf-mirror / Ollama 官方仓库拉取，并在下载前做配置与磁盘门槛检查；不静默下载，需用户显式运行 `model_download.py <id>`。
- 模型许可与商用条款以各仓库 LICENSE 为准；如用于商单/付费内容，请先确认许可（并注意项目形象素材自身的 CC BY-NC-SA 限制）。
