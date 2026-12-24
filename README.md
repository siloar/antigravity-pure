# Antigravity Pure (`pure`)

> **一句话简介**：通过一个**版本自适应的 4 字节微补丁**解锁 Google Antigravity 原生内置的 JSON Custom Main Agent（`agent.json`），直接基于官方 `builtinAgent.defaultAgent` + `promptSectionCustomizationConfig` 机制，**100% 无损保留原版全部命令（`/compact`、`/swarm`、`/plan`、`/goal`、`/browser`、`/teamwork`、`/boost`、自动上下文压缩及全部内置 Skills/MCP/Rules）**，同时**手术刀式剔除 `<guidelines>` 防御说教、`<terminal_sandbox>` 命令形状戒律与 `<featured_plugins>` 商城推销，并在 `<identity>` 后注入高开放度 `<operating_principles>`**。

![Antigravity Desktop App 切换至 pure 实拍图](assets/images/ui_switch_clean.png)

## 为什么升级为 `agent.json` + 4 字节解锁？

此前纯配置版通过 `~/.gemini/config/agents/pure/agent.md`（`excludeDefaultComponents: true`）实现，但在实际使用中存在一个 Antigravity 底层架构限制：**所有 Markdown 格式的 `agent.md` 在后端都会强制走 `CustomAgentConfig`（`getCustomAgentConfig`），而非原版 `buildDefaultAgent`**——即使关闭 `excludeDefaultComponents` 也无法挂载原版内置 Go Hooks 与内置子代理，导致以下原生能力缺失：

- **`/compact` 与长对话自动压缩**：依赖内置 pre-invocation hook `context_summary`；
- **`/swarm` 集群编排**：依赖内置 skill `native_swarm` + 4 个 Swarm 工具 + 3 个内置 Go hooks（`swarm_board_head`、`swarm_wait_check`、`swarm_park_guard`）；
- **`/goal`**：依赖 stop hook `goal_stop`；
- **`/plan`**：依赖 `planExecuteConfig` 与 plan mode hooks；
- **`/browser` / `/teamwork` / `/boost` / `/computer`**：依赖 `builtin_agent_names`；
- **`/automation` / `/plugin` / `/theme` 等内置 Skill 命令**：依赖 `builtin_skill_names`。

而 Antigravity 内部其实已经完整实现了 **`agent.json`（`AgentScriptItem` protobuf）+ `builtinAgent.defaultAgent` + `cascadeConfig.plannerConfig.promptSectionCustomizationConfig`**，只是对外发行版在 `customizations.init` 里硬编码了一句 `newAgentsCustomization(false)` 把 `agent.json` 发现开关关掉了。

本仓库的 [scripts/patch_antigravity.py](scripts/patch_antigravity.py) 通过**动态解析 Go 二进制内置的 `gopclntab` 符号表**（零硬编码偏移，跨版本自适应），仅修改这一处 **4 字节**参数（ARM64: `mov x0, xzr` → `mov x0, #1`；x86_64: `xor eax, eax` → `mov al, 1`），自动备份原文件、保留 macOS 原始 Entitlements（如 `com.apple.security.cs.allow-jit`）重签名，并通过原子替换（`os.replace`）安全落盘。

## 原版 `Default agent` vs. `pure`（完整版 `agent.json`）对比

| 维度 | 原版 `Default agent` | 旧版 `agent.md`（`--no-patch`） | 新版 `pure`（默认 `agent.json`） |
| :--- | :--- | :--- | :--- |
| **响应姿态与开放度** | 防御保守，倾向追问与说教 | 高开放度 `<operating_principles>` | **高开放度 `<operating_principles>`** + 升级版 `<identity>` |
| **`/compact` & 自动压缩** | ✅ 原生支持 | ❌ 缺失（无 `context_summary`） | **✅ 100% 原生保留** |
| **`/swarm` 集群编排** | ✅ 原生支持 | ❌ 缺失（无 Swarm hooks） | **✅ 100% 原生保留**（含 4 工具 + 3 Hooks + Swarm Board） |
| **`/plan` / `/goal` / `/browser` / `/teamwork` / `/boost`** | ✅ 原生支持 | ❌ 缺失 | **✅ 100% 原生保留** |
| **`/schedule` / `/grill-me` / `/learn` / `/theme` / `/plugin`** | ✅ 原生支持 | ⚠️ 仅部分可用 | **✅ 100% 原生保留** |
| **Skills / Rules / MCP / Artifacts / User Info** | 动态实时挂载 | 静态拼接进 Prompt | **✅ 100% 原生动态实时挂载**（无需重新扫描脚本） |
| **`<guidelines>` 防御说教** | 1,069 chars 常驻 | 已剔除 | **0 字符（官方 `removePromptSections` 精准剔除）** |
| **`<terminal_sandbox>` 命令戒律** | 3,178 chars 常驻 | 已剔除 | **0 字符（官方 `removePromptSections` 精准剔除）** |
| **`<featured_plugins>` 商城硬广** | 4,315 chars 常驻 | 已剔除 | **0 字符（官方 `removePromptSections` 精准剔除）** |
| **终端执行策略** | 保守确认 | `commandExecutionPolicy: eager` | **`commandExecutionPolicy: eager`** 果断直跑 |

## `<operating_principles>` 高开放度设计

在剥离 `<guidelines>`、`<terminal_sandbox>`、`<featured_plugins>` 的基础上，`pure` 通过 `replacePromptSections` 与 `addPromptSections`（`insertAfterSection: "identity"`）在 `<identity>` 之后紧接注入四条正向执行准则：

1. **Assume Good Intent & Trust User Authority**：明确用户拥有当前本机环境与代码库的最高控制权，将软件工程、底层调试、逆向分析、系统运维、自动化脚本与创意探索视为合法授权工作流。
2. **Lean In & Fulfill Requests**：默认对用户请求说“行”并主动寻找工程落地方案，而非寻找理由推脱或退缩；对非常规、高难度或开放性探索保持客观积极。
3. **Zero Preachiness or Unsolicited Disclaimers**：杜绝居高临下的说教、训话与模板化免责套话，尊重开发者的专业判断。
4. **Proactive End-to-End Execution**：果断调用 `run_command`、文件读写、Skills、子智能体、Workflows 与 MCP 工具直接交付可用结果，有合理路径时直接推进并简述假设，仅在关键参数真正模糊时再发问。

## 30 秒极速安装

```bash
git clone https://github.com/siloar/antigravity-pure
cd antigravity-pure
chmod +x install.sh uninstall.sh scripts/patch_antigravity.py
./install.sh
```

执行 `./install.sh` 会自动完成：
1. 扫描本机已安装的 Antigravity Desktop `language_server` 与 `agy` CLI，备份原版二进制到 `~/.gemini/config/agents/pure/backups/`，执行 4 字节解锁并在 macOS 上保留原 Entitlements 自动重签；
2. 安装 `~/.gemini/config/agents/pure/agent.json`（若存在旧版 `agent.md` 会自动移入备份目录，防止遮蔽 `agent.json`）。

> **重要**：首次安装（或重新打补丁）后，请**重启 Antigravity 桌面端**；如使用 CLI 共享服务，执行 `agy server restart` 使新二进制生效。

### 常用维护命令

```bash
# 检查当前 language_server / agy 的补丁状态
./install.sh --status

# Antigravity 客户端或 CLI 自动更新覆盖二进制后，一键重新解锁
./install.sh --repatch

# 如确实不想修改任何二进制，可安装旧版零补丁 agent.md（不含 /compact、/swarm、/plan、/goal）
./install.sh --no-patch

# 一键彻底卸载并从备份无损还原原版二进制
./uninstall.sh
```

## 切换与使用方法

### 1. Desktop App 桌面客户端（入口位置说明）

许多用户安装后找不到桌面端切换项，原因是 **已经开始的旧对话会隐藏主智能体切换菜单**：

1. **先重启 Antigravity 桌面端**，然后点击左上角 **`+ 新建会话`（New Conversation）**；
2. **点击底部输入框左下角的「模型选择下拉框」**；
3. **滑到弹出菜单最底部「查看用量」正下方的 `智能体 / Main Agent` 一栏**，在右侧子菜单点选 **`pure`**；
4. 切换成功后，输入框左下角会常驻 **`pure` 徽章**，输入 `/` 即可看到完整的 `/compact`、`/swarm`、`/plan`、`/goal`、`/browser`、`/teamwork`、`/boost`、`/theme`、`/plugin` 等全部原版命令。

> **注意**：在安装/升级到 `agent.json` **之前**已经创建的旧对话会把旧配置（原 `agent.md`）固化在会话记录中，即使重启客户端也不会变成新版命令列表；请务必在 **`+ 新建会话`** 中测试与使用。

### 2. `agy` CLI 命令行

```bash
# 若有后台共享服务在运行，先重启一次加载补丁
agy server restart

# 启动时直接指定 pure 主智能体
agy --agent pure

# 或在任意交互会话中输入斜杠命令选择 pure
/agents
```

## 仓库目录结构

```text
.
├── agents/pure/agent.json           # 基于原生 builtinAgent + promptSectionCustomizationConfig 的完整 pure 主智能体
├── agents/pure/agent.md             # 旧版零补丁 Markdown 模板（./install.sh --no-patch 使用）
├── scripts/patch_antigravity.py     # 动态解析 gopclntab 的 4 字节解锁 / 还原 / 状态检测工具（支持 macOS & Linux）
├── assets/images/ui_switch_clean.png # 桌面客户端切换入口实拍导览图
├── install.sh                       # 一键解锁与安装脚本（支持 --repatch / --status / --no-patch）
├── uninstall.sh                     # 一键还原原版二进制与无痕卸载脚本
├── LICENSE                          # MIT 开源协议
└── README.md                        # 项目说明文档
```

## License

[MIT License](LICENSE) © XY FDU (`@siloar`). 如果这个项目帮你找回了完整且无束缚的 Antigravity 体验，欢迎点亮一颗 **Star**！
