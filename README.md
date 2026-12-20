# 家庭云端 GPU 渲染成员端 Skill（`agy-family-render-client`）

> 面向 **Google Antigravity（反重力）** 及兼容 Agent Skills 规范（Claude Code / Codex 等）的**家庭组成员端自动投递 Skill**：当你在自己的 AI 对话里提出渲染需求时，助手会自动询问**「要不要走家庭云端 GPU 渲染通道？」**——确认后全自动完成**无损副本打包贴图、相机与缺失资产体检、生成 `job.json`、自动上传至共享 Google Drive `01_inbox/`**，并生成可直接发给主机端的通知文案；渲完后还能一键从 `02_output/` 拉回成品。

> 配套主机端调度 Skill：**[`agy-family-render-host`](https://github.com/AresJimmy25/agy-family-render-host)**（由拥有 Google Colab L4 / A100 GPU 算力单元的主机端运行）。

---

## 对话自动触发与全链路闭环

```mermaid
flowchart LR
    U["家庭成员在自己对话说：<br/>帮我渲染这个 Blender 动画"] --> Q{"助手自动询问：<br/>要不要走家庭云端 GPU 通道？"}
    Q -->|"否（仅本机）"| L["退出本 Skill<br/>走常规本机渲染"]
    Q -->|"是（走云端）"| P["1. prepare 无损体检<br/>副本自动 Pack 贴图 · 查相机/缺失资产"]
    P --> S["2. submit 自动投递<br/>生成合规 job.json + 打包 zip → 01_inbox/"]
    S --> N["3. 生成标准通知文案<br/>发给主机端触发 L4 试跑 + A100 出片"]
    N --> F["4. fetch 一键取回<br/>从 02_output/ 下载 MP4 预览 + 帧序列 ZIP"]
```

---

## 核心特性

1. **对话感知、先问再传**：
   - 当你在对话中提到渲染 Blender 场景、4K 高采样静帧、Cycles 动画或重型 Python/AI 脚本时，助手主动询问是否走家庭云端 GPU 通道；未经同意绝不私自上传文件。
2. **源工程零修改 + 自动防紫屏**：
   - 自动在临时暂存目录复制一份副本，调用本机无头 Blender 对**副本**执行 `Pack Resources` 打包外部贴图（**原 `.blend` 绝对不动**），同时自动排除 `.DS_Store` / `*.blend1` 备份文件。
   - 上传前主动拦截「**无激活相机**」或「**硬盘上已缺失的外部贴图**」，避免传到云端白烧主机端算力。
3. **无 Blender 也能识别版本号**：
   - 优先读取本机 Blender 版本（支持 macOS / Windows / Linux 自动探测）；即便电脑没装 Blender，也能直接解析 `.blend`（含 Gzip 压缩及 5.x 新版头）二进制文件头自动识别版本号。
4. **Google Drive 双后端零门槛上传与取回**：
   - **`local_sync`（强烈推荐）**：配合官方 Google Drive 桌面版挂载目录，`setup-local --auto-detect` 一键自动发现共享文件夹，零 API 限流、支持数 GB 大工程；
   - **`gdrive` CLI 后端**：免装桌面版，粘贴主机给你的 `Family-Render-Hub` 共享链接跑一次 `setup-drive <URL>` 即可自动记住 `01_inbox` 与 `02_output`。
5. **一键生成通知文案 + 成品拉回**：
   - 上传完自动生成带文件名、体积、Blender 版本、贴图体检状态与帧范围的微信/群通知文案；
   - 主机端通知完工后，一句话即可从 `02_output/` 自动下载 `*_preview.mp4`（手机直看）与 `*_frames.zip`（无损后期帧序列）。

---

## 环境要求

- Python **3.9+**（纯标准库，**零第三方 pip 依赖**，跨 macOS / Windows / Linux）
- 已获得主机端共享的 **`Family-Render-Hub`** Google Drive 文件夹的 **编辑者（Editor）** 权限
- 以下任选其一：
  - **推荐**：安装 [Google Drive for Desktop](https://www.google.com/drive/download/)，并在 Drive 网页右键共享的 `Family-Render-Hub` →「**整理 → 添加快捷方式**」到「我的云端硬盘」；
  - 或在 Antigravity 启用 `gdrive` 插件。

---

## 安装到 Antigravity / Agent Skills（自动全局安装，1 分钟）

> 本 Skill 默认**全局安装**到 `~/.gemini/config/skills/family-render-client`（在你的所有工作区与对话中自动生效，无需每个项目单独装）。

### 方式一：直接让 Antigravity 一句话自动全局安装（最省事）
在对话里发送：
> 「帮我把 `https://github.com/AresJimmy25/agy-family-render-client` 自动全局安装到 `~/.gemini/config/skills/`」

### 方式二：终端一行自动全局安装（macOS / Linux / Windows 通用）
```bash
git clone https://github.com/AresJimmy25/agy-family-render-client.git && python3 agy-family-render-client/install.py
```
> Windows（PowerShell）若无 `python3`，执行：
> ```powershell
> git clone https://github.com/AresJimmy25/agy-family-render-client.git; py .\agy-family-render-client\install.py
> ```
> 支持状态检查（`--check`）、覆盖升级（直接重跑 `install.py`）与卸载（`--uninstall`）。

---

## 首次绑定共享网盘（仅需一次）

### 方式 A：Google Drive 桌面版（推荐，零限流）
```bash
# 自动探测本机挂载的 Family-Render-Hub 目录
python3 skills/family-render-client/scripts/family_render_client.py setup-local --auto-detect --member-name "你的称呼"

# 或显式指定路径
python3 skills/family-render-client/scripts/family_render_client.py setup-local \
  "~/Library/CloudStorage/GoogleDrive-your-email@example.com/My Drive/Family-Render-Hub" \
  --member-name "你的称呼"
```

### 方式 B：直接通过共享链接绑定（`gdrive` CLI）
```bash
python3 skills/family-render-client/scripts/family_render_client.py setup-drive \
  "https://drive.google.com/drive/folders/<主机发给你的文件夹ID>" \
  --member-name "你的称呼"
```

---

## 日常使用

装好之后**完全不需要背命令**！
1. 你在 Antigravity 里直接说：**「帮我把这个 `客厅夜景.blend` 渲染成 1–120 帧动画」**；
2. 助手会自动问你：**「要不要走家庭云端 GPU 渲染通道？」** → 你选**「是」**；
3. 助手自动体检打包贴图、上传至 `01_inbox/`，并给出通知文案，你复制发给主机端即可；
4. 主机端说渲好后，你对助手说：**「把 `02_output` 里刚渲好的成品拉回桌面」**，自动下载到位！

### 命令行速查
```bash
# 查看绑定状态与本机 Blender 检测
python3 skills/family-render-client/scripts/family_render_client.py status

# 无损副本预检 + 自动打包贴图体检
python3 skills/family-render-client/scripts/family_render_client.py prepare "./客厅夜景.blend"

# 自动打包 job.json 并上传至 01_inbox/，打印通知文案
python3 skills/family-render-client/scripts/family_render_client.py submit "./客厅夜景.blend" \
  --job-name "客厅夜景_v1" --mode animation --frames "1-120"

# 仅本地打包预览（不上传）
python3 skills/family-render-client/scripts/family_render_client.py submit "./客厅夜景.blend" --dry-run

# 查看 02_output 已完成成品 & 拉取最新成品到本地
python3 skills/family-render-client/scripts/family_render_client.py outputs
python3 skills/family-render-client/scripts/family_render_client.py fetch latest --dest ~/Downloads/Family-Renders
```

---

## 离线单元测试

```bash
python3 -m unittest discover -s tests -v
```

---

## 许可证

[MIT License](./LICENSE)
