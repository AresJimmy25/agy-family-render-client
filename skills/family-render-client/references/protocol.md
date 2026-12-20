# Family-Render-Hub 通信协议规范（v1）

主机端（`agy-family-render-host`）与家庭成员端（`agy-family-render-client`）通过共享 Google Drive 文件夹 **`Family-Render-Hub/`** 解耦协作，**双方绝不共享账号密码或 OAuth Token**。

---

## 1. 共享目录契约

```text
Family-Render-Hub/
├── 00_使用指南与模板/       # 成员使用指南 + 3 份 job.json 模板（只读参考）
├── 01_inbox/               # 成员端投递目录（单 .blend / .zip / 任务文件夹）
├── 02_output/              # 主机端成品交付目录（按 <任务名>_<模式>_<时间戳>/ 存放）
└── 03_archive/             # 渲染完成后主机端自动移入的原任务归档
```

---

## 2. `job.json` 字段规范

### Blender 渲染任务（`"type": "blender"`，默认）

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `type` | string | `"blender"` | `"blender"` 或 `"python"` |
| `job_name` | string | 文件名 | 任务展示名称（支持中文，内部自动加短哈希防重名） |
| `submitted_by` | string | `""` | 提交成员称呼（选填） |
| `blend_file` | string \| null | 自动探测 | 包内相对路径（禁止 `..` 与绝对路径），单 `.blend` 可留空 |
| `blender_version` | string | `"5.3"` | `"auto"`、`"4.2"`、`"4.5"`、`"5.3"` 或精确三段 `"4.5.3"` |
| `mode` | string | `"auto"` | `"auto"` / `"still"` / `"animation"` |
| `frames` | string \| int \| null | `null` | `null`/`"scene"` 沿用工程帧范围；支持 `"1"`、`"1-120"`、`"1-120:2"`、`"1,50,120"` |
| `smoke_frame` | int \| null | `null` | L4 单帧冒烟帧号（默认取 `frames` 首帧） |
| `samples` | int \| null | `null` | 覆盖 Cycles 采样数，`null` 沿用工程设置 |
| `resolution` | `[w, h]` \| null | `null` | 覆盖分辨率，`null` 沿用工程设置 |
| `fps` | number \| null | `null` | MP4 预览帧率，`null` 读取工程 fps（回退 24） |
| `format` | string | `"SCENE"` | `"SCENE"` / `"PNG"` / `"OPEN_EXR"` / `"OPEN_EXR_MULTILAYER"` / `"JPEG"` |
| `gpu` | string | `"A100"` | 正式渲染卡型白名单：`T4` / `L4` / `G4` / `A100` / `H100` |
| `smoke_gpu` | string | `"L4"` | 冒烟试跑卡型白名单（推荐 `L4`） |
| `encode_mp4` | bool | `true` | 多帧动画是否同时生成 H.264 `*_preview.mp4` |
| `force_cycles` | bool | `true` | 无头 Linux 云端强制切换 Cycles GPU（避免 EEVEE 缺显示上下文崩溃） |
| `notes` | string | `""` | 成员备注 |

### Python / AI 渲染脚本任务（`"type": "python"`）

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `type` | string | `"python"` | 固定为 `"python"` |
| `entry` | string | 必填 | 包内入口脚本相对路径（如 `"run.py"`） |
| `args` | `string[]` | `[]` | 传给入口脚本的命令行参数 |
| `requirements` | `string[]` | `[]` | 需在云端 `pip install` 的包列表 |
| `requirements_file` | string \| null | `null` | 包内 `requirements.txt` 相对路径 |
| 约定环境变量 | — | — | 云端注入 `FRH_OUTPUT_DIR`（脚本将成品写入该目录）与 `FRH_RUN_MODE`（`smoke` / `render`） |

---

## 3. 交付产物契约（`02_output/<任务名>_final_<YYYYMMDD_HHMM>/`）

- **静帧任务**：
  - `frame_XXXXX.png`（或 `.exr` / `.jpg`）
  - `render_report.json`（含 GPU 型号、OPTIX/CUDA 状态、单帧耗时、缺失资产审计、SHA-256）
- **动画任务（>1 帧）**：
  - `<job_name>_preview.mp4`（`libx264` + `yuv420p` + `+faststart`，手机/微信直看）
  - `<job_name>_frames.zip`（`ZIP_STORED` 无损全帧序列 + `blender.log`）
  - `render_report.json`
