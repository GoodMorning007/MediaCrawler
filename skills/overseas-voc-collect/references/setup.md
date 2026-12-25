# 安装和运行

需要 Python 3.11+ 及网络访问能力。以下路径从仓库根目录运行。复制 skill 时需保留完整目录。

```bash
python -m venv .venv-overseas
# macOS / Linux
source .venv-overseas/bin/activate
# Windows PowerShell 改用 .venv-overseas\Scripts\Activate.ps1
python -m pip install -r skills/overseas-voc-collect/requirements.txt
```

默认用 `python skills/overseas-voc-collect/scripts/start.py runs/new-run` 打开卡片，填写产品、问题、日期、关键词、社区、分类及数量，点确认后自动采集。配置在运行目录 confirmed-config.json 中自动保存。已有配置通过 --prefill 路径预填。

无浏览器时由 AI 复制 `skills/overseas-voc-collect/assets/config.example.json` 并填写本轮配置。sources 只列需要采集的平台。样例里的 NVIDIA 分类只适用于该分类内容。时间必须有时区，统一采用含起点、不含终点的 `[date_from,date_to)`，需要包含某日全天时将终点写为次日零点。

## 凭据

```bash
# macOS / Linux，只在自己的终端里填入真实值
export GITHUB_TOKEN='自己的Token'
export YOUTUBE_API_KEY='自己的Key'
```

```powershell
# Windows PowerShell
$env:GITHUB_TOKEN='自己的Token'
$env:YOUTUBE_API_KEY='自己的Key'
```

NVIDIA Forum 读取公开 JSON，Reddit 使用 Arctic Shift 存档，不读取 Reddit 登录凭据。GitHub 无 Token 时最多发现 35 个 Issue，服务端仍可能拒绝或限流。YouTube 必须有可用的 API Key 和服务配额。`.env` 不会自动加载，不把密钥填入 JSON。

## 弹窗入口

```bash
python skills/overseas-voc-collect/scripts/start.py runs/pilot-001 --limit 5
# 已有参数时预填
python skills/overseas-voc-collect/scripts/start.py runs/formal-001 --prefill runs/pilot-001/confirmed-config.json
```

默认等待 600 秒，关闭或超时即结束，不发送采集请求。--no-open 用于仅返回本机表单地址，由宿主展示给用户。点确认前先保存配置和已配置状态，随后自动采集，用户无需再手动运行 run。结果优先交付采集结果.xlsx。论坛分类、Reddit 社区以及各平台上限分别填写，平台能力差异在卡片内说明。

## 无浏览器的配置文件入口

```bash
python skills/overseas-voc-collect/scripts/collect.py preflight --config collection-config.json
python skills/overseas-voc-collect/scripts/collect.py run --config collection-config.json --output runs/pilot-001 --limit 5
python skills/overseas-voc-collect/scripts/collect.py validate runs/pilot-001
```

检查 `manifest.json` 和几条原文后，用新目录正式执行：

```bash
python skills/overseas-voc-collect/scripts/collect.py run --config collection-config.json --output runs/formal-001
python skills/overseas-voc-collect/scripts/collect.py validate runs/formal-001
python skills/social-voc-analysis/scripts/prepare_analysis.py runs/formal-001
```

输出目录必须尚不存在；重复执行不会覆盖。脚本会创建父目录。返回码 0 表示完成配置边界内的处理（不代表全网覆盖）；2 表示配置范围内部分失败或触及已知截断；1 表示配置、输出或验证错误。preflight 返回 2 表示本地运行条件不足。

`--limit 5` 限制每平台各自的发现数量：论坛最多 5 主题，GitHub 最多 5 Issue，Reddit 最多选 5 帖且缩小为前两个社区和前两个词，YouTube 每个关键词最多 5 个视频。它不是总记录数或 HTTP 次数预算。评论数量另由配置限制，多个关键词会增加请求。request_delay_seconds 对成功的论坛/Reddit 请求及 PyGithub 生效，YouTube 在每次调用前也等待此间隔。

## 离线重新导出

```bash
python skills/overseas-voc-collect/scripts/collect.py report runs/formal-001
```

只读取已有数据，不采集。Excel 和 summary 可重建，items/raw 作为原始档案保留。

## 失败后的处理

读取 manifest 中每平台 warnings 和 error，再决定扩大上限、减少关键词、调整时间范围或补配权限。失败前已经生成的记录会立即保存为规范化快照，普通平台异常后仍导出已取得数据；原始响应也保留。强制终止进程会留下 status=running 的未完成目录，不能当作正式完成结果。没有自动恢复命令，应另建目录补采，分析前明确选版并合并。

raw 与规范化快照包含公开作者信息。对外转发前按共享范围处理；不要将运行数据提交进公开仓库。建议在项目 .gitignore 排除 runs/、虚拟环境和配置文件，交付根目录的 GITIGNORE_ADDITIONS.txt 提供可追加的条目。
