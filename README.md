# Sequoia-X: 王者回归 | The King Returns

> A 股量化选股系统 V2 | A-Share Quantitative Stock Selection System V2

---

## 简介 | Introduction

Sequoia-X V2 是面向 A 股市场的量化选股系统，基于现代 Python 工程化标准从零重构。
系统以 OOP 架构、向量化计算和增量数据更新为核心设计原则，每日收盘后自动选股并推送至飞书群。

数据层使用 [baostock](http://baostock.com)（免费、无需注册、无限流）拉取历史及增量日 K 数据（后复权），
存储于本地 SQLite，彻底规避东方财富反爬问题。

---

## 两种运行模式

```bash
python main.py               # 日常模式：8进程增量补数据 + 跑策略 + 飞书推送（2~3分钟）
python main.py --backfill     # 回填模式：全市场历史K线一次性灌入（约12分钟）
```

---

## 内置策略 | Strategies

| 策略 | 说明 |
|---|---|
| **TurtleTrade** | 海龟突破：20日新高 + 成交额过亿 + 阳线防诱多，按涨幅排序 |
| **MaVolume** | 均线+放量突破 |
| **HighTightFlag** | 高而窄的旗形整理突破 |
| **LimitUpShakeout** | 涨停洗盘回踩确认 |
| **UptrendLimitDown** | 上升趋势中的跌停反包 |
| **RpsBreakout** | 欧奈尔 RPS 相对强度突破 |
| **ZGeV7** | 超卖反转（生产主力）：J<20 + 连续3日缩量 + 距60日高回撤≥25% + 近5日无放量 + 36f 评分，强市日改买强势方向 |

### 生产端纪律

- **大盘闸门（默认关闭）**：`ZGeV7Strategy._INDEX_MA20_GATE=True` 时要求沪深300 收盘站上 MA20 才开仓。注意定档回测并未启用该过滤（`presets._new_backtester` 把 `market_ok` 覆盖成全 True），打开即偏离已验证配置，属可选防守开关。
- **持仓卖出提醒**：`data/holdings.json` 维护成本与买入日，`main.py` 每次运行后按定档规则判定「盈利绿柱放量 / 月末盈利清仓」，命中即私聊推送 Kim。定档无止损，亏损持仓不提醒卖出。
- **口径**：卖出判定走腾讯前复权日线；库内当日未落库时丢弃盘中准K线，避免量能误判。


---

## 快速开始 | Quick Start

### 环境要求

- Windows 10/11 + Python >= 3.10（勾选 Add to PATH）

### Windows 一键上手（推荐）

新机器 clone 仓库后：

```bash
# 1. 安装 uv 并装依赖（也可 pip install .）
pip install -U uv
uv sync --extra dev

# 2. DSA 已作为普通子目录包含在主仓，无需初始化 submodule

# 3. 从模板生成 .env，编辑填写推送配置
copy .env.example .env
```

日常操作**全部通过 Web 控制台完成**，根目录只保留一个启动脚本：

| bat | 作用 |
|---|---|
| `run.bat` | 回测 Web 配置页 + 工具箱（http://127.0.0.1:8765），选股/扫描/同步/回填/测试全在页面执行 |

命令行等价写法：`python main.py` / `python scripts/intraday_scan.py` / `python scripts/sel_today.py`。

### 1. 安装依赖

```bash
# 推荐使用 uv（快速包管理器）
uv sync

# 或者 pip
pip install .
```

### 2. 回测 Web 配置页（含工具箱）

双击 `run.bat`（或 `python backtest_web.py`），浏览器打开 http://127.0.0.1:8765：

- **回测配置**：左侧表单与定档配置同步，支持保存/加载配置、4 窗口对比
- **看盘与研究**：A 股行情、K 线、选股结果，以及可选的单股深度分析
- **🧰 工具箱**：页面内置 `sync / backfill / scan / sel / test` 等工具的一键执行，
  输出实时回传、可强制结束；回测与脚本同时只能跑一个

### 3. 单股深度研究（可选）

深度研究由主仓内的 `services/daily-stock-analysis` 普通子目录作为独立 sidecar 提供。它使用独立的 `.venv-dsa` 和配置文件；未安装或启动失败时，`run.bat` 会跳过该服务，原有行情、选股和回测仍可正常使用。

```bat
REM 首次安装（推荐 Python 3.11）
py -3.11 -m venv .venv-dsa
.venv-dsa\Scripts\python.exe -m pip install -U pip
.venv-dsa\Scripts\python.exe -m pip install -r services\daily-stock-analysis\requirements.txt

REM DSA 的 LLM、新闻和数据源密钥使用自己的配置文件
copy services\daily-stock-analysis\.env.example services\daily-stock-analysis\.env
```

编辑 `services\daily-stock-analysis\.env`。若本机已登录 MyFlicker，可使用 `GENERATION_BACKEND=flick_cli`、`FLICK_PROJECT_ID=<当前项目 ID>`，无需传统 LLM API Key；也可配置常规 LiteLLM 渠道。根目录 `.env` 中的 `DSA_BASE_URL` 默认保持 `http://127.0.0.1:8000`。之后双击 `run.bat` 会自动启动 DSA 并检查健康状态。

### 4. 配置环境变量

```bash
cp .env.example .env
# 编辑 .env，填写飞书 Webhook URL
# 可选：配置 WXPUSHER_APP_TOKEN / WXPUSHER_UIDS 后，推送优先走微信（WxPusher），失败自动回退飞书
```

### 5. 首次回填历史数据

```bash
python main.py --backfill
```

约 12 分钟完成 ~5200 只 A 股历史后复权日 K 数据回填。

### 6. 日常运行

```bash
python main.py
```

建议配合 crontab 每个交易日收盘后自动执行：

```cron
15 19 * * 1-5 cd /root/Sequoia-X && .venv/bin/python main.py >> log.txt 2>&1
```

---

## 目录结构 | Project Structure

```
Sequoia-X/
├── main.py                      # 入口：argparse 分发日常/回填模式
├── backtest_zge.py              # ZGe 通用回测引擎（复权/T+1/台账，experiments 依赖）
├── backtest_web.py              # 回测 Web 配置页（+ backtest_web.html）
├── run.bat                      # 唯一启动脚本：打开 Web 控制台
├── scripts/                     # 独立工具脚本（均可在 Web 工具箱运行）
│   ├── intraday_scan.py         # 盘中预扫描（14:45 定时任务调用）
│   ├── sel_today.py             # 最新交易日选股确认
│   ├── refresh_industry_map.py  # 刷新行业映射 data/industry_map.json
│   └── refresh_market_cap.py    # 刷新市值缓存 data/market_cap.json
├── services/
│   └── daily-stock-analysis/     # 多市场单股深度研究 sidecar（主仓普通子目录）
├── .venv-dsa/                    # DSA 独立 Python 环境（不入 git）
├── log/                          # 运行日志（logger 自动落盘 sequoia.log，不入 git）
├── experiments/                 # 消融/参数实验脚本（依赖根目录 backtest_zge）
├── sequoia_x/                   # 核心包
│   ├── core/                    # config / logger
│   ├── data/engine.py           # 数据引擎（baostock 回填 + 增量同步 + SQLite）
│   ├── strategy/                # 策略（生产入口 zge_v7.py）
│   ├── backtest/                # 通用回测框架（datasource/metrics/presets/records）
│   └── notify/                  # 推送（飞书/WxPusher/KIM）
├── tests/                       # 单元 + 属性测试（hypothesis）
├── archive/                     # 一次性/探针脚本归档（不入 git）
└── data/                        # SQLite 库 + 缓存 + 台账（运行时生成，不入 git）
```

---

## 数据说明

- **数据源**：[baostock](http://baostock.com)（免费、无需注册、无限流）
- **复权方式**：后复权（hfq）— 历史价格不变，适合增量存储，避免除权导致数据错乱
- **存储**：本地 SQLite（`data/sequoia_v2.db`），可直接拷贝到其他机器使用
- **日常增量**：8 进程并行通过 baostock 拉取，2~3 分钟完成全市场更新

---

## 换新 PC 迁移 | Migration

1. 安装 Python 3.10+（勾选 Add to PATH），clone 本仓库
2. `pip install -U uv && uv sync --extra dev` 装依赖；`copy .env.example .env` 后编辑填写推送配置
3. 如需单股深度研究，按上文建立 `.venv-dsa` 并配置 `services\daily-stock-analysis\.env`
4. 恢复数据（见下节），或在 Web 工具箱跑「全量回填历史 K 线」
5. 双击 `run.bat` 打开控制台，工具箱跑一次「日常选股 + 推送」验证流程

### 数据恢复

`data/` 不入 git（仅 `data/incremental/` 例外），换机时需从备份（本地/网盘）恢复以下文件到 `data/`：

| 文件 | 说明 | 无备份时的替代方案 |
|---|---|---|
| `sequoia_v2.db` | 主库（历史 K 线，553MB，gzip 后 346MB，超出 GitHub 单文件限制） | `python main.py --backfill` 全量回填，或重放增量快照 |
| `watchlist.txt` | 自选池 | 手工重建 |
| `industry_map.json` | 行业映射缓存 | `python scripts/refresh_industry_map.py` 重建 |
| `market_cap.json` | 市值缓存 | `python scripts/refresh_market_cap.py` 重建 |

**行情增量快照**：每晚 full-sync 结束后由 `scripts/export_incremental.py` 导出当日全市场日线到
`data/incremental/YYYYMMDD.csv.gz`（约 227KB/日，6,944 行），随 git 提交，可逐日重放：

```bash
python scripts/export_incremental.py                   # 导出库内最新交易日（夜间脚本自动调用）
python scripts/export_incremental.py --date 2026-12-10  # 补导出漏跑的日期
python scripts/export_incremental.py --all-months       # 按月补档全部历史（36 个月，约 137MB）
python scripts/export_incremental.py --import           # 把已有快照灌入主库（幂等 upsert，400 万行约 90 秒）
```

`--all-months` 产出 `data/incremental/monthly/YYYYMM.csv.gz`（3.8–5.1MB/月，远低于 GitHub 单文件限制），
`--import` 用 `rglob` 同时重放日快照与月快照；两者重叠的日期由 upsert 去重。

`.env` 含密钥不入 git，需手工从旧机拷贝或重建。

---

## 许可证 | License

MIT
