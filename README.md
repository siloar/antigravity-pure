# Antigravity Pure (`pure`)

> **一句话简介**：在不修改任何二进制文件、不引入异构第三方框架的前提下，利用 Google Antigravity 原生开放的 `mainAgent` + `excludeDefaultComponents: true` 机制，**手术刀式剔除内置防御说教、命令形状戒律与插件商城硬广，并注入高开放度积极成事准则（`<operating_principles>`）** —— 100% 无损保留原版身份、全部 **17 个核心内置工具**、**Artifacts**、**Skills** 与 **MCP** 生态。

![Antigravity Desktop App 切换至 pure 实拍图](assets/images/ui_switch_clean.png)

## 为什么要做这个项目？

许多重度开发者在使用 Antigravity Desktop App (`v2.42+`) 与 `agy` CLI (`v1.6+`) 时，常会感到模型“束手束脚”、动辄反问或说教，且首轮上下文开销异常庞大。通过对本地会话 SQLite 库（`conversations/*.db` 中 `gen_metadata` 表的真实请求载荷）进行逐行审计，可以清楚看到默认配置的开销构成：

- **首轮空载即消耗 22,873 Input Tokens**（Desktop App 默认 System Prompt 长达 **415 行 / 48,064 字符**；CLI 默认达 **375 行 / 35,223 字符** / **19,718 Tokens**）。
- **默认内置的多重防御束缚与商城推销**：
  - `<guidelines>`（`1,094 chars`）：防御性拒答与防绕过约束；
  - `<terminal_sandbox>`（`3,215 chars`）：5 条 Shell 命令形状限制（限制 `$(...)` 命令替换、变量展开与链式执行）；
  - `<subagents>` 内置 `browser` 禁令墙（`9,023 chars` 模块中包含约 `7,000 chars` 的 `Refuse directly...` 条款）；
  - `<featured_plugins>`（`4,721 chars`）+ `search_marketplace`：每轮对话固定携带的插件商城推销清单。

利用 Antigravity 官方支持的 **Custom Main Agent** 机制，只需将精调后的 `~/.gemini/config/agents/pure/agent.md` 放入全局配置目录，即可在零二进制补丁的前提下卸除冗余束缚，并把默认工作姿态从“被动防御”切换为“积极接单、端到端交付”。

## 原版 `Default agent` vs. `pure` 对比

| 维度 | 原版 `Default agent` | `pure` 纯净高开放度主 Agent |
| :--- | :--- | :--- |
| **响应姿态与开放度** | 防御保守，倾向反复追问与风险说教 | **高开放度 `<operating_principles>`**：默认信任本机开发者授权与善意、积极寻找落地路径、零说教废话 |
| **核心内置工具** | 18 个（含 `search_marketplace` 商城推销） | **完整保留全部 17 个核心内置工具**（含原生画图 `generate_image` / `run_workflow` / 子智能体编排） |
| **Artifacts 交互视图** | 原生支持 | **100% 原汁原味保留**（Alerts、Mermaid、Carousels、KaTeX、行号文件链接） |
| **Skills 与 MCP 生态** | 默认挂载 | **100% 无损继承**（`inheritMcp: true` + 安装脚本自动扫描挂载本机全部 `SKILL.md` 与功能规则） |
| **防御禁令与命令戒律** | `<guidelines>` + `<terminal_sandbox>` + `browser` 7,000 字禁令 | **0 字符（彻底清零）** |
| **插件商城硬广** | `<featured_plugins>`（4,721 字符每轮常驻） | **0 字符（彻底清零）** |
| **终端执行策略** | 保守确认 | `commandExecutionPolicy: eager` 果断直跑 |

## `<operating_principles>` 高开放度设计

除剥离防御模块外，`pure` 在 `<identity>` 之后紧接注入了四条正向执行准则：

1. **Assume Good Intent & Trust User Authority**：明确用户拥有当前本机环境与代码库的最高控制权，将软件工程、底层调试、逆向分析、系统运维、自动化脚本与创意探索视为合法授权工作流。
2. **Lean In & Fulfill Requests**：默认对用户请求说“行”并主动寻找工程落地方案，而非寻找理由推脱或退缩；对非常规、高难度或开放性探索保持客观积极。
3. **Zero Preachiness or Unsolicited Disclaimers**：杜绝居高临下的说教、训话与模板化免责套话，尊重开发者的专业判断。
4. **Proactive End-to-End Execution**：果断调用 `run_command`、文件读写、Skills、子智能体、Workflows 与 MCP 工具直接交付可用结果，只在关键参数真正冲突不明时才简短发问。

## 30 秒极速安装

克隆仓库并运行安装脚本（自动备份旧配置，并自动扫描链接你本机已安装的内置与自定义 `SKILL.md` 及功能规则）：

```bash
git clone https://github.com/siloar/antigravity-pure
cd antigravity-pure
chmod +x install.sh
./install.sh
```

安装完成后会生成 `~/.gemini/config/agents/pure/agent.md`。

如需随时无痕回退到官方默认状态：

```bash
./uninstall.sh
```

## 切换与使用方法

### 1. Desktop App 桌面客户端（入口位置说明）

许多用户安装后找不到桌面端切换项，原因是 **已经开始的旧对话会隐藏主智能体切换菜单**：

1. **先点击左上角 `+ 新建会话`（New Conversation）**（若刚安装完，可先按 `Cmd + R` / `Ctrl + R` 刷新窗口）；
2. **点击底部输入框左下角的「模型选择下拉框」**（例如 `Gemini Helium Extra High`）；
3. **滑到弹出菜单最底部「查看用量」正下方的 `智能体 / Main Agent` 一栏**，在右侧子菜单点选 **`pure`**；
4. 切换成功后，输入框左下角会常驻 **`pure` 徽章**，后续每次新建会话都会自动保持 `pure`，无需重复切换。

### 2. `agy` CLI 命令行

```bash
# 启动时直接指定 pure 主智能体
agy --agent pure

# 或在任意交互会话中输入斜杠命令选择 pure
/agents
```

## 仓库目录结构

```text
.
├── agents/pure/agent.md             # 零硬编码路径的可移植 pure 主智能体模板
├── assets/images/ui_switch_clean.png # 桌面客户端切换入口实拍导览图
├── install.sh                       # 自动扫描本机 Skills 与规则的一键安装脚本
├── uninstall.sh                     # 一键无痕回退卸载脚本
├── LICENSE                          # MIT 开源协议
└── README.md                        # 项目说明文档
```

## License

[MIT License](LICENSE) © XY FDU (`@siloar`). 如果这个项目帮你找回了丝滑无束缚的 Antigravity 体验，欢迎点亮一颗 **Star**！
