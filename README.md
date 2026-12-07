# wxbridge

把个人微信群接到 [CowAgent](https://github.com/zhayujie/CowAgent) 的桥接脚本。

**它不是微信官方机器人**：读取微信桌面版本地数据库里的群消息，用 GUI 自动化把回复发回群里，大模型部分走 CowAgent 自带的 OpenAI 兼容 Chat API。

## 能力

- 监听指定微信群，按前缀触发：`小吕，你好`（触发词可改）
- 三档路由：
  1. **快速直答** —— 普通问句，不调用工具，约 5–12 秒
  2. **Agent 工具模式** —— 含「查 / 搜 / 天气 / 算 / 文件 / 提醒」等词时放开工具
  3. **群聊分析** —— 含「分析群聊 / 总结群里 / 刚才聊了什么」等词时，读最近 160 条群消息（上限 8000 字符）作为上下文再回答
- 每群独立会话上下文（`conversation_id = wxgroup:<群ID>`），分析用独立会话
- 回复会 @ 提问人；长回复自动切段

## 环境要求

- Windows + 微信桌面版 **4.1.12+**（已在 4.2.1.11 实测）
- Python 3.10+（开发机为 3.12.7）
- 一个已启动的 CowAgent，且已开启 Chat API

> 若在某个受限工作区内运行（例如通过 DSH 启动），注意工作区内新建的 python.exe 可能带 `Low Mandatory Level`，会读不到微信进程；把 venv 建在工作区外（如 `D:\wxbridge`）即可。

## 安装

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy bridge_config.example.json bridge_config.json
```

## 配置 CowAgent

在 CowAgent 的 `config.json` 中开启：

```json
{
  "external_api_enabled": true,
  "external_api_token": "sk-你的随机-token"
}
```

重启 CowAgent。token 填到 `bridge_config.json` 的 `cow_token`。

## 使用

```powershell
# 列出所有微信群及 ID
.\.venv\Scripts\python.exe bridge.py --list

# 加入 / 移除监听群
.\.venv\Scripts\python.exe bridge.py --add 群名
.\.venv\Scripts\python.exe bridge.py --remove 群名

# 只测 CowAgent 接口，不碰微信
.\.venv\Scripts\python.exe bridge.py --test "你好"

# 启动（Windows 包装脚本）
run_bridge.cmd

# 停止
stop_bridge.cmd
```

运行期间需要：微信保持登录、窗口可见、屏幕不锁屏（GUI 自动化发消息的硬要求）。

## 配置说明

字段都在 `bridge_config.example.json` 里，重点几个：

| 字段 | 含义 |
|---|---|
| `triggers` | 触发前缀；`["小吕，", "小吕,"]` 表示必须以此开头才会回复 |
| `reply_at_sender` | 回复时是否 @ 提问人 |
| `plain_mode` | 是否启用快速直答 |
| `hybrid_mode` | 是否按关键词切回 Agent 工具模式 |
| `analysis_mode` | 是否启用群聊分析 |
| `analysis_limit` / `analysis_chars` | 分析时读取的消息条数与字符预算 |
| `max_reply_chars` | 单条回复最大字数，超过会切段 |

## 风险（务必阅读）

- 本项目使用 UI 自动化和本地数据库读取，**不是微信官方接口**，违反微信使用协议，存在账号被限制的理论风险；低频问答风险较低但不为零。
- `WeChatGUI()` 初始化时会对微信进程做一次「热激活」（往 `Weixin.dll` 写一个字节开启无障碍树），不重启微信，但属于对进程内存的写操作。
- 不要让机器人在群里高频群发；被举报是触发风控的主要原因。
- 请勿把 `bridge_config.json`、token 或真实群 ID 提交到公开仓库。

## 许可

MIT
