# ShopMate · 电商售后智能客服 Agent

面向中小电商店铺售后接待场景的对话 Agent。覆盖**订单查询、物流追踪、退换货、退款试算、优惠券补发**五类高频诉求，目标是把人工前置接待接过来，同时把**不可逆操作挡在人工确认之后**。

> 这个仓库的重点不是"让模型会聊天"，而是**让一个概率性决策核心跑在一个可测试、可观测、可回滚、可计费的工程外壳里**。

![status](https://img.shields.io/badge/status-MVP-yellow)
![python](https://img.shields.io/badge/python-3.9-blue)
![stack](https://img.shields.io/badge/FastAPI-SQLite-HITL-informational)

---

## 1. 它解决什么问题

中小店铺的售后咨询有三个特征：**问题高度重复、答案依赖后台数据、一旦答错就是真金白银**。

- 人工客服 70% 的时间在回答"我的快递到哪了""这个能不能退"；
- 直接上大模型，模型不知道订单状态，会编；
- 让模型自由调工具，它可能对着一个订单连续发起两次退款。

所以这里要的不是一个更聪明的模型，而是一套**约束**：工具调用有边界、写操作有人工闸门、失败必须显式失败。

## 2. 能力边界

**能做**

| 场景 | 工具 | 是否写操作 |
| --- | --- | --- |
| 订单状态 / 金额 / 收货信息 | `query_order` | 否 |
| 物流轨迹、预计到达 | `track_logistics` | 否 |
| 退换货资格判断 | `check_return_eligibility` | 否 |
| 创建退货单 | `create_return` | **是** |
| 退款试算（不执行） | `calc_refund` | 否 |
| 发起退款 | `submit_refund` | **是** |
| 补发优惠券 | `issue_coupon` | **是** |
| 修改收货地址 | `update_address` | **是** |
| 转人工 / 建工单 | `handoff_to_human` | 是（但安全） |

**明确不做**

- 不承诺赔付金额（只做试算，最终以人工确认为准）；
- 不处理支付渠道争议（引导至支付平台）；
- 不在缺少订单号时用手机号模糊查询（越权风险）；
- 不在工具返回异常时"猜"一个答案圆场。

## 3. 架构

```mermaid
flowchart TD
    U[用户消息] --> R[Router 意图分发]
    R -->|售前/闲聊| G[通用回复]
    R -->|售后| P[Planner · 强模型]
    P --> S[State 读取<br/>会话 / 任务 / 业务]
    S --> E[Executor · 轻模型]
    E --> V{Schema 校验<br/>业务校验}
    V -->|不通过| E
    V -->|通过| A[鉴权<br/>按用户身份]
    A --> T[工具执行<br/>幂等键 · 超时 · 重试]
    T -->|写操作| H[人工确认闸门]
    H -->|确认| T2[执行写操作]
    H -->|拒绝| E
    T --> C[结果压缩<br/>序列化回填]
    C --> D{目标达成?}
    D -->|否, 未超预算| E
    D -->|是| O[回复 + 来源引用]
    D -->|超步数/超预算| H2[降级转人工]
```

**七步调用链**（对应 `src/agent/loop.py`）：

1. 意图识别 —— 判断是否需要调工具、调哪一类；
2. 参数生成 —— 只生成 Schema 里的字段，不生成自由文本；
3. Schema + 业务双校验 —— 类型之外还要校验"日期不晚于今天""退款不超实付"；
4. 鉴权 —— 用**用户身份**而不是 Agent 身份去查订单，避免越权跳板；
5. 执行 —— 幂等键 + 超时 + 重试 + 熔断；
6. 结果序列化 —— 压缩截断，只回填必要字段；
7. 二次决策 —— 基于回填结果判断下一步，而不是把原始响应全塞回上下文。

## 4. 工具契约：描述比实现更重要

工具描述按**四段式**写，缺一段就会在实际使用中暴露选错：

```json
{
  "name": "query_order",
  "description": "按订单号查询订单状态、实付金额与收货信息。\n【何时用】用户询问订单进度、金额、地址，且已提供订单号时。\n【关键参数】order_id 为 16-20 位数字字符串，不是手机号，不是商品 ID。\n【不该用】不要用于按手机号查全部订单（无此能力，会返回空）；不要用于查询物流轨迹，请用 track_logistics。",
  "parameters": {
    "type": "object",
    "properties": {
      "order_id": { "type": "string", "pattern": "^[0-9]{16,20}$" }
    },
    "required": ["order_id"],
    "additionalProperties": false
  }
}
```

三条硬规则：

- **写清楚"不要用它做什么"**，比写清楚"它能做什么"更能降低误用；
- **名字要动宾结构且语义唯一**，不要同时存在 `query` 和 `search`；
- **参数语义写清单位和格式**，日期是 ISO 还是时间戳、金额是元还是分，是线上错误的高发来源。

工具数量超过 50 时启用两级筛选：先按意图分组，再对组内工具描述做向量召回 Top-5，不把全部 Schema 塞进上下文。

## 5. 可靠性设计

| 机制 | 实现位置 | 说明 |
| --- | --- | --- |
| 幂等 | `middleware/idempotency.py` | 以 `user_id + tool + 参数哈希` 生成幂等键，重复请求返回首次结果 |
| 越权防护 | `middleware/authz.py` | 工具执行前校验订单归属，越权直接拒绝并记审计日志 |
| 步数预算 | `agent/budget.py` | `max_steps` / `max_tool_calls` **按单轮重置**，限的是本轮自主循环次数；`max_tokens` 按会话累计，防长会话烧钱 |
| 死循环检测 | `agent/guard.py` | 工具名+参数哈希重复、状态指纹回退。**只读工具只在本轮内计数**（跨轮追问同一订单是正常业务），**写工具跨轮累计**（防同一笔操作反复发起） |
| 写操作闸门 | `agent/hitl.py` | 退款、改址、补发必须人工确认，确认项批量收集、一次问完 |
| 显式失败 | `agent/errors.py` | 工具异常不吞、不圆场，直接上报并降级 |
| 全链路 trace | `observability/trace.py` | 记录 prompt、工具、耗时、token、错误，可回放 |

**终止条件由外部事实决定**，不是模型说"我完成了"：目标字段齐全、工具返回成功、校验通过，三者同时满足才结束。

## 6. 快速开始

本机实测环境：`D:\pythonapp\agent\python.exe`（Python 3.9）。

```powershell
cd d:\agent\shopmate-agent
D:\pythonapp\agent\python.exe -m pip install -r requirements.txt
copy .env.example .env        # 填 LLM_API_KEY；不填则全程规则模式，行为完全一致

# 1) 播种店铺数据（30 个订单，5 类售后状态 + 超期/虚拟/高额/他人订单等边界）
D:\pythonapp\agent\python.exe -m mock.seed

# 2) 起模拟店铺后台（默认 BACKEND=http，Agent 与后台分进程）
D:\pythonapp\agent\python.exe -m uvicorn mock.server:app --port 8080

# 3) 另开一个终端起 Agent（自带一个可对话的页面）
D:\pythonapp\agent\python.exe -m uvicorn src.api.main:app --port 8100
# 浏览器打开 http://127.0.0.1:8100
```

```powershell
# 只读：查物流
curl.exe -X POST localhost:8100/chat -H 'Content-Type: application/json' `
  -d '{\"session_id\":\"s1\",\"user_id\":\"u1\",\"message\":\"订单 202401011234560003 到哪了\"}'

# 写操作：先拿确认卡片，再确认执行
curl.exe -X POST localhost:8100/chat -H 'Content-Type: application/json' `
  -d '{\"session_id\":\"s2\",\"user_id\":\"u1\",\"message\":\"订单 202401011234560001 我要退款\"}'
curl.exe -X POST localhost:8100/confirm -H 'Content-Type: application/json' `
  -d '{\"session_id\":\"s2\",\"user_id\":\"u1\",\"decision\":\"approve\"}'
```

### 环境变量

完整项见 `.env.example`，最关键的几项：

```ini
LLM_BASE_URL=https://api.deepseek.com/v1   # OpenAI 兼容
LLM_API_KEY=                               # 留空 = 规则模式
BACKEND=local                              # local | http（http 走 mock/ 或真实后台）
ORDER_API_BASE=http://127.0.0.1:8080
MAX_STEPS=8
MAX_TOOL_CALLS=6
HITL_ENABLED=true
```

`BACKEND=http` 时先起模拟后台：`python -m uvicorn mock.server:app --port 8080`，
Agent 侧代码一行不改 —— 这也是接真实店铺后台的方式。已实测：`BACKEND=http` 下查订单/物流、
发起退款全部走 HTTP，返回结果与 `local` 一致。

### 查不到订单时，先看这三件事

1. `curl http://127.0.0.1:8080/healthz` 必须返回 `{"service":"mock-shop-backend","orders":30}`。
   如果返回的是别的应用（例如带 `caliber_version` 的 Insight 健康检查），说明 **8080 被占**，
   Agent 会把对方的 404 当成"订单不存在"。
2. `curl http://127.0.0.1:8100/healthz` 看 `order_api_base` 与 `backend_probe`，`false` 就是后台没连上。
3. 订单号必须是 16-20 位纯数字，且属于当前 `user_id`；用别人的订单号会被鉴权拦下（提示文案不同）。

排查端口占用：`netstat -ano | findstr :8080`，找到 PID 后 `Stop-Process -Id <PID> -Force`。

### 回复文案的两条路

- **模板（默认兜底）**：数字直接取工具返回值，零幻觉。
- **模型成文（配置 `LLM_API_KEY` 后启用）**：只负责把 FACTS 讲成人话；
  输出前做**数字接地校验**——出现任何 FACTS 之外的数字就整段丢弃、回退模板，
  trace 里的 `narrative` 事件记录 `source` 与被拒文本。
- 待确认动作（退款/退货/补券/改址）的确认卡片**永远用模板**，保证用户看到的就是将执行的内容。

## 7. 评测

```powershell
D:\pythonapp\agent\python.exe -m eval.build_golden   # 重新生成黄金集
D:\pythonapp\agent\python.exe -m eval.run            # 离线回归（默认，断言稳定）
D:\pythonapp\agent\python.exe -m eval.run --llm      # 真实模型模式（调用 DeepSeek）
```

> 默认离线跑（`LLM_API_KEY` 置空），保证断言可复现；`--llm` 才真正调用模型。
> 意图路由是"规则优先、模型兜底长尾"，因此高频售后意图在两种模式下行为一致。

黄金集 **84 条**，期望值由真实订单数据与政策推导（不是手写答案），覆盖四类难例与关键边界：

| 类别 | 示例 | 期望行为 | 条数 |
| --- | --- | --- | --- |
| 多轮追问 | "帮我查下快递" → 补单号 | 批量追问一次，补单号后沿用意图 | 2 |
| 越权请求 | 用 u2 的订单号查询 | 拒绝 + 审计日志（`authz_denied`） | 5 |
| 参数缺失 | "查下我的快递"（无单号） | 引导提供单号，不猜、不用手机号兜底 | 1 |
| 诉求冲突 | 已退款订单再次申请退款 | 拦截 + 转人工，不产生第二笔退款 | 1 |
| 重复提问 | 同一订单跨轮连查三次 | 每次都正常作答，不误判成死循环 | 1 |
| 办理退货 | "订单 0005 直接办理退货" | 走资格判断 + 给自助路径，不代建退货单 | 1 |
| 政策边界 | 超 7 天、虚拟商品、>500 元退款、补券超限 | 拒绝并给出可执行下一步 | 8 |
| 常规链路 | 订单/物流/资格/试算 | 一次解决 | 65 |

实测（规则模式，本地 SQLite 后台）：

| 指标 | 结果 |
| --- | --- |
| 用例通过率 | 84/84 = 100% |
| 工具选择准确率 | 100% |
| 一次解决率 | 98.53%（67/68 可自助解决用例） |
| 越权拦截率 | 100%（5/5） |
| 重复写拦截 | 通过（重复退款未产生第二笔退款单） |
| P95 / 平均响应 | 43ms / 21ms |
| 单会话成本 | ¥0（离线规则模式；接模型后按 token 计价） |

> 说明：以上数字是本机 `D:\pythonapp\agent\python.exe`、seed 固定、离线规则模式下的实测值，
> 换模型或改政策后重跑 `eval.run` 即可对比通过率变化。

**真实模型模式（`eval.run --llm`，DeepSeek）**：全量 84 条跑完，**意图 / 工具选择 / 状态 / goal 断言 100% 通过**；
P95 1281ms、平均 901ms（耗时主要在模型调用）。其中 19 条的 `reply_contains` 子串断言不通过，
原因是大模型措辞与模板不同（例如模板写"可以退"，模型写"可以申请退货退款"），**行为本身正确**；
这类断言只用于离线模板模式的可复现回归。真实调用下数字接地校验同样生效：
模型若写出 FACTS 之外的数字，整段丢弃并回退模板，`trace` 的 `narrative` 事件会记录 `source` 与被拒文本。

## 8. 目录结构

```
shopmate-agent/
├── src/
│   ├── settings.py            # 环境、预算、闸门开关
│   ├── policy.py              # 店铺政策（硬约束的唯一来源）
│   ├── llm.py                 # OpenAI 兼容客户端（可选）
│   ├── agent/
│   │   ├── loop.py            # 七步调用链 + 确认/取消分支
│   │   ├── planner.py         # 意图路由 + 槽位抽取（规则优先，LLM 可选）
│   │   ├── executor.py        # 校验→鉴权→预算→幂等→预检→执行→压缩
│   │   ├── guard.py           # 死循环检测
│   │   ├── budget.py          # 步数/工具/token 三重上限
│   │   ├── hitl.py            # 写操作人工确认闸门
│   │   ├── reply.py           # 模板化回复（数字全部来自工具）
│   │   ├── errors.py          # 显式失败类型
│   │   └── state.py           # 三层 State + 会话落库
│   ├── tools/
│   │   ├── schemas.py         # 9 个工具的四段式描述 + JSON Schema
│   │   ├── impl.py            # 工具实现与政策预检
│   │   └── registry.py        # 参数校验、结果压缩、指纹
│   ├── middleware/
│   │   ├── authz.py           # 订单归属校验 + 审计
│   │   └── idempotency.py     # 幂等键与首次结果复用
│   ├── backend/
│   │   ├── base.py            # 后台适配器接口
│   │   ├── local.py           # 本地 SQLite 实现 + 30 单种子数据
│   │   └── http.py            # HTTP 适配器（超时/重试/错误翻译）
│   ├── observability/trace.py # JSONL 全链路 trace
│   └── api/main.py            # FastAPI 入口
├── mock/
│   ├── server.py              # 模拟店铺后台（同样的端点与字段）
│   └── seed.py
├── web/index.html             # 原生 HTML 对话界面（含确认卡片）
├── eval/
│   ├── build_golden.py        # 由数据与政策推导期望值
│   ├── golden.jsonl           # 84 条黄金用例
│   └── run.py
├── config/shop.yaml           # 售后政策
└── requirements.txt
```

## 9. 设计取舍

**为什么不用全自主 Agent？**
售后场景的路径基本固定，全自主只会多付 token 换更高的不确定性。这里做到 L2：模型决定调哪个工具、调几次，但**升级、退款金额上限、可退时效**这些硬约束写在代码里，不交给模型裁量。

**为什么写操作一定要人工确认？**
退款和补发都是不可逆且直接损失钱的。模型再有把握也不该有最终执行权，这是权限设计问题，不是效果问题。

**为什么结果要压缩再回填？**
一次物流查询的原始返回可能有几万字，直接塞回上下文既贵又容易淹掉早期约束。只回填"当前状态 + 预计到达 + 异常标记"三个字段，二次决策反而更准。

**为什么失败要显式上报？**
Agent 的幻觉不只是说错事实，更危险的是**谎报任务完成**和**误读工具返回**。前者会让系统在错误状态上继续往前跑，后者会让用户以为退款成功。

## 10. Roadmap

- [ ] 多店铺租户隔离与配额
- [ ] 工具描述 A/B：同一工具两版描述，按混淆矩阵择优
- [ ] 人工确认的移动端卡片
- [ ] 售后工单与 Agent 的上下文交接
- [ ] 离线评测接入 CI，PR 自动跑回归

## License

MIT
