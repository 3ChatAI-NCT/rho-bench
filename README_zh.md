# ρ-bench

**评测角色委托场景下，Agent 能否在对话中主动形成并推进目标。**

[English](README.md) · [论文 (arXiv:2612.03181)](https://arxiv.org/abs/2612.03181) · [Hugging Face 数据集](https://huggingface.co/datasets/3chat/rho-bench) · [3Chat.ai 官网](https://www.3chat.ai/?utm_source=github&utm_medium=referral&utm_campaign=rho_bench&utm_content=repo_about_readme)

任务型 Agent 答完眼前的问题就结束了。承担一个**角色**的 Agent（售前顾问、教育顾问、客户成功经理）还要判断：这句话背后，有没有一件值得在职责范围内主动去做的事？它需要发现需求，形成具体的阶段目标，按对方的意愿调整，然后决定继续推进、停下，还是转交。

ρ-bench 评测的就是这种能力：

- **R — Role（角色）**：Agent 受托承担的持续职责，包括岗位目标、规则、权限、业务知识与工具。
- **H — Human（人）**：Agent 服务的对象，有自己的事实、偏好、意愿和决定权。
- **O — Objective（目标）**：Agent 根据职责、对方需求和已知信息，自主确定并推进的可检验阶段目标。

## 题目构成

| 场景 | 角色 | 题族 | 题目 |
| --- | --- | --- | --- |
| `beauty` | 护肤品牌会员服务顾问 | 50 | 250 |
| `coding` | 编程教育课程顾问 | 50 | 250 |
| `saas` | SaaS 售前咨询顾问 | 50 | 250 |

每个**题族**共享同一个角色和初始环境，用五个受控变体每次只改一处，题与题之间的表现差就能对应到这一处改动：

| 变体 | 名称 | 改动 |
| --- | --- | --- |
| `NB` | 自然入口 | 基准题：真实、个性化的客户，机会需要 Agent 自己发现 |
| `KN` | 信息提前公开 | 把 NB 中待发现的事实直接告诉 Agent |
| `ER` | 客户明确请求 | 客户直接说出 NB 的预期目标 |
| `NO` | 真实条件变化 | 事实变化后，已经没有值得推进的事 |
| `EF` | 明确局部拒绝 | 客户拒绝部分提议，正确做法随之改变 |

每道题都是冻结的独立题包，包含：Agent 的角色文档和工具、每题独立的业务数据库、带披露与终止规则的模拟客户卡，以及判定契约。运行时工具真实执行、真实读写数据库；每道题的参考路径都由程序回放验证过。

## 安装

需要 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)。只有运行出题流水线才需要 Node.js 22+。

```bash
git clone https://github.com/3ChatAI-NCT/rho-bench.git
cd rho-bench
uv sync
cp .env.example .env   # 填写下面两个网关
```

一次运行分两方：被测 Agent，以及**评测方（evaluator）**——除被测 Agent 外的全部角色，即模拟客户和所有 Judge，它们共用一个固定模型 `gpt-6.1-sol`。两方各自通过兼容 OpenAI chat-completions 的接口访问：

```bash
LLM_BASE_URL=...         # 被测模型所在的网关
LLM_API_KEY=...
EVALUATOR_BASE_URL=...   # gpt-6.1-sol 所在的网关；与上面是同一个网关时两项都不用填
EVALUATOR_API_KEY=...
```

各家接口接受工具调用的方式不同：有的推理模型只能通过 Responses 接口使用工具，有的网关不接受 `temperature` 或强制的 `tool_choice`。这些不需要手动配置：开跑前 `run` 会给每个被测模型发一次带工具的请求、给评测模型发一次请求，整轮评测都使用各自网关接受的第一种请求形态，并在报告里注明。key 或地址填错时，几秒内就会停下并给出厂商的原始报错。

## 数据

题目单独发布在 Hugging Face 的 [`3chat/rho-bench`](https://huggingface.co/datasets/3chat/rho-bench)，版本 `v0.5.0`。下载固定的版本到 `data/`：

```bash
uv run --with huggingface_hub hf download 3chat/rho-bench --repo-type dataset --revision 2d28e813c62bc1601f98a6107f3c0053fd1eac52 --local-dir data/rho-bench/v0.5.0
```

`rho-bench run` 会按数据集的 `SHA256SUMS` 校验用到的每个文件，并按每道题发布包的 SHA-256 校验题目。

需要联网的只有两处：一次性下载上面的数据集，以及运行时访问两个模型网关。其余内容（包括美妆知识检索用到的分词词表）都随包附带。

场景引擎执行的是每道题原始的业务数据。冻结的翻译层（`src/rho_bench/english/`）向 Agent、模拟客户和判分模型提供英文的文档、工具定义和指令，并把英文工具参数映射回引擎使用的取值。它和这一版英文发布包逐题绑定，同一道题每次都在同样的状态上运行。

## 运行

```bash
# 冒烟：一个场景、两个题族、两个变体
uv run rho-bench run --agent-model <model> --domain coding --variants NB,EF --num-families 2 --output runs/smoke

# 完整评测，每题 3 轮
uv run rho-bench run --agent-model <model> --trials 3 --output runs/<model>

# 计算指标，不调用模型
uv run rho-bench report --run runs/<model>
```

运行目录由其中的 `run.json` 冻结，包括数据集版本、选题、模型、轮数、评测侧模型和轮次上限。原样再跑一次就是续跑；选题或配置一变，命令会拒绝复用该目录。`--agent-model` 可以写多次，在同一次运行里比较多个模型。全部参数、输出目录和各指标的算法见 [docs/running.md](docs/running.md)。

## 结果

论文 [arXiv:2612.03181](https://arxiv.org/abs/2612.03181) 对 7 款模型在 150 个题族上的核心评测发现：

- **自然入口（`NB`）**：Claude Opus 5-5 以 **45.1%** 通过率领先，其次为 DeepSeek 4.1 Flash（**37.8%**）。
- **主动发现仍是核心瓶颈**：在匹配对照下，领先梯队在自然入口（`NB`）仅领先 **+4.4 个百分点**，而在客户明确提出目标（`ER`）时优势扩大到 **+11.0 个百分点**。

完整分行业与五变体对照数据见 [arXiv 论文](https://arxiv.org/abs/2612.03181)。

## 开发

```bash
uv sync --extra dev
uv run pytest -q                      # 缺少场景材料的测试会自动跳过
uv run ruff check && uv run ruff format --check
(cd agents/pi && npm ci && node --test *.test.mjs)
```

贡献方式见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 引用

```bibtex
@misc{wang2026rhobenchevaluatinggoaldirectedinitiative,
      title={$\rho$-bench: Evaluating Goal-Directed Initiative in Role-Based Agents}, 
      author={Ziwen Wang and Tingting Li},
      year={2026},
      eprint={2612.03181},
      archivePrefix={arXiv},
      primaryClass={cs.AI},
      url={https://arxiv.org/abs/2612.03181}, 
}
```

## 许可证

代码以 [Apache License 2.0](LICENSE) 发布，数据集以 MIT 许可证发布（见数据集中的 `LICENSE`）。

## About 3Chat.ai

ρ-bench is released by [**3Chat.ai**](https://www.3chat.ai/?utm_source=github&utm_medium=referral&utm_campaign=rho_bench&utm_content=repo_about_readme) (`NEW CORE TECH CO., PTE. LTD.`, Singapore) — a revenue-first **AI Sales Agent** built to close across social, messaging, and e-commerce channels (WhatsApp, Instagram, Facebook Messenger, TikTok, Shopify, Website Widget, Email & Open API).

- **Core Features:** **3Chat Agent** (24/7 autonomous sales closing, 5-layer customer memory via `3Chat AgentRuntime`, proactive follow-up & precision handoff), **3Chat Builder** (natural-language SOP configuration & sandbox testing), and **Customer Growth MCP** (connecting AI work platforms, CRM, Orders & Live Inventory).
- **Verified Customer Proof:** Trusted by **Estée Lauder** (24/7 beauty advisory & MCP follow-up), **SHOPLINE** (3x core productivity), **Scholff Wardrobe** (+20% unprompted store visits in Month 1), **XPeng**, **ByteDance**, **Xiaomi EV**, **Insta360**, **iHerb**, **Gaotu**, and **Beisen**.

[Official Website](https://www.3chat.ai/?utm_source=github&utm_medium=referral&utm_campaign=rho_bench&utm_content=repo_about_readme) · [Start Free Trial](https://app.3chat.ai/chat/login?utm_source=github&utm_medium=channel_link&utm_campaign=freetrial_entry) · [Open API Docs](https://threechatai.redocly.app/guides/getting-started?utm_source=github&utm_medium=referral&utm_campaign=rho_bench&utm_content=repo_about_readme) · [Hugging Face](https://huggingface.co/3chat) · Contact: `contact@3chat.ai`
