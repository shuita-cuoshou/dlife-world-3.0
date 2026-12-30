# 数字生命 3.0 · 住在壁纸里的她，现在有自己的情绪与边界

> **作者 B站：搓手水獭**（UID 1867317685）· https://space.bilibili.com/1867317685
> 关注、三连、评论区点单，项目持续更新：
> - 《我在电脑壁纸里，养了个活的 AI 数字生命》 https://www.bilibili.com/video/BV1K7SYzyEc9/
> - 《我不再是提线木偶》 https://www.bilibili.com/video/BV1Az2FzzEix/
> - 《窗帘：我招谁惹谁了》 https://www.bilibili.com/video/BV1aR2TzrEKK/
>
> 这是「搓手水獭」的 AI 桌宠 / 数字生命养成连载的 3.0 开源整合包：她住在 Windows 桌面壁纸的海面小屋里，有连续的人格、情绪、心理学遗忘与作息，说话由大模型驱动、动作由别人手工绑好骨头的模型执行。

## 3.0 到底多了什么

| 层 | 内容 |
|---|---|
| **本地人格内核** | 稳定人格卡（身份、大五、依恋风格、价值观红线、说话锚点）+ P0–P6 优先级与 R1–R7 冲突融合规则；所有参数写在本地 JSON，可手改可 A/B |
| **情绪识别 + 心理学遗忘** | 19 个细腻感受词 × 七情（底/冲双时间尺度）+ 11 个语气杠杆；快衰（羞 0.5h / 怕 0.7h）、慢衰（失落 120h）、情景痕迹幂律遗忘与 FAB 偏差、依恋按年慢衰、承诺与红线永久不衰减、间隔重提触发再巩固 |
| **独立时间线程** | `persona_core/clock.py` 每 10s 按真实墙钟推进情绪衰减与需求漂移、每 30s 原子落盘；与对话事件共用内核锁，API 网络调用在锁外，重启自动恢复状态 |
| **意图 × 约束（V3.1）** | 意图层给出 `动作 + 方向 + 幅度 + 表情`，约束层 `action_constraints.json` 按红线/困饿/深哀做 **否决**、按低心情/傲娇/未消解冲突做 **调制**（降幅度、改朝向、保留情绪表情），不再让显式指令一票绕过情绪 |
| **四路同源表达** | 语气、表情、骨骼动作、声音情绪出自同一次裁决；`whale_rig_bridge.js` 分别下发 `place / do / setExpr`，动作与表情可叠加 |

## 快速开始

1. 需要 Python 3.11+（托管环境建议）、ffmpeg、以及一个 OpenAI 兼容的大模型 API Key（DeepSeek / 通义 / 智谱 / Kimi 均可）：
   ```bash
   cd digital-life/brain
   python brain.py set api --preset deepseek --key <你的Key>
   ```
   > 项目坚持「必接大模型、不设台词桥兜底」：没配 Key 时气泡会提示未接通，不编假台词。
2. 下载**别人手工绑好骨头的完整大肥鱼 Plus 模型包**（第三方资产，不含在本仓库）：
   ```bash
   curl -# -L "https://github.com/xuejianxianzun/Coopanion-DeepSeek-Whale-Plus/archive/refs/heads/main.zip" -o whale-plus.zip
   ```
   解压后放到本仓库上一级的 `../手工绑骨模型_Coopanion大肥鱼Plus/Coopanion-DeepSeek-Whale-Plus-main/`（由 `world_server.py` 的 `/whale-rig/` 只读映射读取，不修改包内任何文件）。
3. 启动世界：
   ```bash
   python wallpaper_world/world_server.py --port 8770
   ```
   浏览器打开 http://127.0.0.1:8770/wallpaper 查看；需要贴到桌面壁纸层再运行 `python wallpaper_world/wall_host.py`。
4. 调试接口：`GET /api/state`、`GET /api/persona`（人格状态与时钟统计）、`POST /api/interact {"text":"..."}`。

## 自检

```bash
python digital-life/brain/test_brain.py
python digital-life/brain/test_v3.py
python 情绪状态引擎/emotion_system/selftest.py
python 情绪状态引擎/persona_core/selftest.py
python 情绪状态引擎/persona_core/selftest_clock.py
python 情绪状态引擎/persona_core/selftest_v31.py
```
合计 194 项检查，覆盖并发、原子持久化、重启恢复、否决/调制/放行三档裁决。

## 自愿赞赏 · 支持作者

如果这个项目让你开心，欢迎**自愿**扫码赞赏一下，请作者喝杯咖啡（微信赞赏码，单笔不超过 200 元；非强制、非售卖、不含任何付费解锁内容）。
也欢迎到 B站「搓手水獭」关注、三连、充电支持。

![微信赞赏码](assets/donate.png)

## 授权与署名

见 [`NOTICE.md`](NOTICE.md)。角色形象与衍生资产 **CC BY-NC-SA 4.0，仅非商用**；转载与二次分发须保留署名。
