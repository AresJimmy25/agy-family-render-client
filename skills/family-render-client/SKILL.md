---
name: family-render-client
description: >-
  家庭云端 GPU 渲染成员端 Skill（自动询问是否上云 → 无损副本打包贴图 → 生成 job.json → 自动投递 Google Drive 01_inbox
  → 生成通知主机文案与 02_output 成品取回）。凡用户在对话中表达任何 3D/Blender 渲染需求（如「帮我渲染这个场景」「把这个 Blender 动画渲出来」
  「渲染 4K / 高采样静帧」「用云端 GPU 跑这个渲染/PyTorch 脚本」「交到家庭云端渲染」「去 02_output 拉回渲染成品」），
  即触发本 Skill：第一步先主动询问用户是否走家庭云端 GPU 渲染通道；若用户确认，则全自动完成体检打包、上传至共享 Google Drive
  Family-Render-Hub/01_inbox/ 并产出可直接发给主机端的通知消息。
---

# 家庭云端 GPU 渲染成员端（`family-render-client`）

本 Skill 面向家庭组成员（使用自己的电脑与 Antigravity / Claude Code / Codex 对话），与主机端 [`agy-family-render-host`](https://github.com/AresJimmy25/agy-family-render-host) 配套协作。核心体验是：**你有渲染需求时，助手自动问一句“要不要走家庭云端 GPU 渲染？”——你点“是”，剩下的打包贴图、校验相机、生成 `job.json`、上传共享网盘和写通知文案全部自动搞定！**

> **安装位置约定**：本 Skill 默认全局安装于 `~/.gemini/config/skills/family-render-client`（下文 `<skill_dir>` 默认即为此路径），全工作区自动生效；如被要求安装本仓库，务必执行仓库根目录的 `python3 install.py` 自动走全局安装。

---

## 一、触发与询问闸门（第 0 步，必须执行）

每当用户在对话中提出以下任一需求，且用户尚未明确指定「只在本机渲染」或「直接上传家庭云端」时：
- 要渲染 `.blend` 工程（静帧、动画、Cycles、高分辨率 4K、体积光/玻璃等重场景）；
- 要运行较重的 GPU 渲染 / AI 推理 / Python 视频处理脚本；

**必须先向用户发出这一条简洁询问（如支持多选题工具则用选择题，否则纯文本单问）：**

> 检测到你有 GPU 渲染需求，**要不要走家庭云端 GPU 渲染通道**？
> 1. **走家庭云端 GPU 渲染（推荐）**：我会自动为你检查并无损打包贴图、生成 `job.json` 并自动上传到共享 Google Drive 的 `Family-Render-Hub/01_inbox/`，再给你一段通知文案发给主机端开跑（L4 单帧试跑 → A100 全速出片）。
> 2. **仅在本机渲染**：不走共享云端，按常规本机流程处理。

- **若用户选「仅在本机渲染」**：立即退出本 Skill，正常走本地渲染流程，不再打扰。
- **若用户选「走家庭云端 GPU 渲染」**（或用户一开始就明确说「走家庭云端渲染 / 上传云端渲」）：直接进入下方 5 步自动化投递流水线。

---

## 二、自动投递 5 步流水线

### Step 1：检查共享网盘绑定状态
```bash
python3 <skill_dir>/scripts/family_render_client.py status
```
- **若已绑定**（`local_sync` Google Drive 桌面版同步目录 或 `gdrive` CLI 共享目录）：直接进入 Step 2。
- **若首次使用尚未绑定**：
  - 先尝试自动探测本机 Google Drive 桌面版挂载目录：
    ```bash
    python3 <skill_dir>/scripts/family_render_client.py setup-local --auto-detect
    ```
  - 若未自动找到，只需向用户要一次**共享文件夹信息**（二选一，配一次永久有效）：
    1. **推荐（Google Drive 桌面版）**：把共享的 `Family-Render-Hub` 添加快捷方式到自己的网盘并同步到本地后，执行：
       ```bash
       python3 <skill_dir>/scripts/family_render_client.py setup-local "<本机挂载的 Family-Render-Hub 路径>" --member-name "<你的称呼>"
       ```
    2. **免装桌面版（Antigravity `gdrive` 插件）**：拿到主机分享的 `Family-Render-Hub` 链接或目录 ID 后，执行：
       ```bash
       python3 <skill_dir>/scripts/family_render_client.py setup-drive "<共享文件夹链接或ID>" --member-name "<你的称呼>"
       ```
       （自动解析并记住 `01_inbox` 与 `02_output` 目录 ID。）

### Step 2：无损副本预检与自动打包贴图（绝不改写原工程！）
```bash
python3 <skill_dir>/scripts/family_render_client.py prepare "<工程路径(.blend 或目录)>"
```
该命令会在临时暂存目录对**工程副本**自动完成：
1. **自动识别 Blender 版本**（优先读取本机 Blender 版本，未装 Blender 时直接解析 `.blend` 文件头字节）；
2. **自动读取场景元信息**：主相机是否存在、当前渲染引擎、自带帧范围、FPS、分辨率、Cycles 采样数；
3. **自动无损打包外部贴图**：若本机安装了 Blender，对**暂存副本**执行 `Pack Resources`（原 `.blend` 零修改），彻底根治云端紫屏；
4. **缺失资产与大缓存体检**：
   - 若检测到**无主相机（`has_camera: false`）**或**本机硬盘上已缺失的外部贴图（`missing_on_disk` 非空）**：立即向用户列出具体文件名，建议补齐后再传（避免浪费主机端算力）；
   - 若检测到**外部物理烘焙缓存（流体/布料/VDB）**：提醒一并放入工程目录打包；
   - 若场景当前引擎为 EEVEE：善意提示云端会自动切 Cycles GPU（`force_cycles: true`）。

### Step 3：一句话确认投递参数（缺什么才问什么）
把 Step 2 体检结果简洁展示给用户，只确认必要项（用户未提出修改则全部沿用 `.blend` 原设置）：
- 静帧还是动画？帧范围是否沿用工程默认（如 `1-120`）？
- Blender 版本（自动填检测值，如 `5.3` / `4.5`）是否准确？
- 是否需要覆盖采样数 / 分辨率？

### Step 4：自动打包并上传到共享 Google Drive `01_inbox/`
确认后执行一条命令完成 `job.json` 校验、打包 `.zip`（自动排除 `.DS_Store`、`__MACOSX`、`*.blend1` 备份文件）并自动投递到共享 `01_inbox/`：
```bash
python3 <skill_dir>/scripts/family_render_client.py submit "<工程路径>" \
  --job-name "<任务名>" \
  --mode <auto|still|animation> \
  --frames "<帧范围，沿用默认可省略>" \
  --blender-version "<如 5.3，自动检测可省略>"
```
- Python / AI 脚本任务同样一行提交：
  ```bash
  python3 <skill_dir>/scripts/family_render_client.py submit "<脚本目录>" \
    --type python --entry "run.py" --job-name "<任务名>"
  ```
- 若当前尚未绑定任何网盘后端，可加 `--dry-run` 仅生成合规压缩包与 `job.json`，由用户手动拖入网盘。

### Step 5：输出可直接发送给主机端的通知文案
`submit` 成功后会自动打印一段标准化通知文案（含上传文件名、大小、Blender 版本、贴图打包校验状态、帧范围与规格），直接呈现给用户复制发到家庭群 / 微信通知主机端即可。

---

## 三、成品取回流程（主机端通知“渲好了”之后）

当用户说「帮我看看云端有哪些渲好的成品」或「把刚才渲好的成品下载到桌面/项目目录」时：
```bash
# 查看 02_output/ 已完成成品列表
python3 <skill_dir>/scripts/family_render_client.py outputs

# 拉取最新（或指定名称）成品目录到本地
python3 <skill_dir>/scripts/family_render_client.py fetch latest --dest "<本地保存目录>"
python3 <skill_dir>/scripts/family_render_client.py fetch "<成品目录名>" --dest "<本地保存目录>"
```
拉回后汇报本地路径（`*_preview.mp4` 预览片、`*_frames.zip` 无损帧序列或 PNG/EXR 静帧原图、`render_report.json`）。

---

## 四、成员端安全与礼仪红线

1. **原件不可变**：`prepare` / `submit` 永远只在暂存副本上执行 `Pack Resources` 和打包，绝不覆盖用户源 `.blend`。
2. **先问再传**：未经用户明确确认「走家庭云端渲染」，绝不私自把用户本地工程上传到共享网盘。
3. **禁止越权动他人目录**：成员端脚本只向 `01_inbox/` 写入新任务、从 `02_output/` 只读拉取成品，绝不删除或修改 `03_archive/` 或他人的任务文件。
4. **软件边界提示**：若用户要渲染 After Effects / C4D + Octane/Redshift / UE5 等非 Linux 无头工程，明确说明当前家庭云端通道原生支持 Blender（Cycles）与 Python/AI 脚本，建议先私聊主机端另行安排。
