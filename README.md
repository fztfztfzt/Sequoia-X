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

---

## 快速开始 | Quick Start

### 环境要求

- Windows 10/11 + Python >= 3.10（勾选 Add to PATH）

### Windows 一键上手（推荐）

新机器 clone 仓库后，双击根目录 `setup.bat` 即可完成：安装 uv → `uv sync` 装依赖 → 从模板生成 `.env`。

日常操作全部有对应 bat（双击或命令行均可，支持传参；已存在 `.venv` 时自动优先使用）：

| bat | 作用 |
|---|---|
| `setup.bat` | 新机一键配置环境（uv + 依赖 + .env） |
| `sync.bat` | 日常模式：增量同步 + 跑策略 + 推送 |
| `backfill.bat` | 全量回填历史 K 线（约 12 分钟） |
| `scan.bat` | 盘中预扫描（14:50 尾盘买入判定） |
| `sel.bat` | 最新交易日选股结果确认 |
| `web.bat` | 回测 Web 配置页 + 工具箱（http://127.0.0.1:8765） |
| `test.bat` | 运行单元测试 |

命令行等价写法：`python main.py` / `python scripts/intraday_scan.py` / `python scripts/sel_today.py`。

### 1. 安装依赖

```bash
# 推荐使用 uv（快速包管理器）
uv sync

# 或者 pip
pip install .
```

### 2. 回测 Web 配置页（含工具箱）

双击 `web.bat`（或 `python backtest_web.py`），浏览器打开 http://127.0.0.1:8765：

- **回测配置**：左侧表单与定档配置同步，支持保存/加载配置、4 窗口对比
- **🧰 工具箱**：页面内置 `sync / backfill / scan / sel / test` 五个脚本的一键执行
  （与根目录 bat 完全等价），输出实时回传、可强制结束；回测与脚本同时只能跑一个
- `setup.bat` 仅用于新机装机，需在命令行运行，不在页面提供

### 3. 配置环境变量

```bash
cp .env.example .env
# 编辑 .env，填写飞书 Webhook URL
# 可选：配置 WXPUSHER_APP_TOKEN / WXPUSHER_UIDS 后，推送优先走微信（WxPusher），失败自动回退飞书
```

### 4. 首次回填历史数据

```bash
python main.py --backfill
```

约 12 分钟完成 ~5200 只 A 股历史后复权日 K 数据回填。

### 5. 日常运行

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
├── setup.bat / sync.bat / ...   # Windows 一键脚本（见上表）
├── scripts/                     # 独立工具脚本
│   ├── intraday_scan.py         # 盘中预扫描（14:45 定时任务调用）
│   ├── sel_today.py             # 最新交易日选股确认
│   ├── refresh_industry_map.py  # 刷新行业映射 data/industry_map.json
│   ├── refresh_market_cap.py    # 刷新市值缓存 data/market_cap.json
│   └── resume_backfill.py       # 断点续传回填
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
2. 双击 `setup.bat`（装 uv → 装依赖 → 生成 `.env`）
3. 编辑 `.env` 填写推送配置（飞书 Webhook / WXPUSHER / KIM）
4. 恢复数据（见下节），或双击 `backfill.bat` 全量回填
5. 双击 `sync.bat` 验证日常流程；`test.bat` 跑一遍测试

### 数据恢复

`data/` 不入 git，换机时需从备份（本地/网盘）恢复以下文件到 `data/`：

| 文件 | 说明 | 无备份时的替代方案 |
|---|---|---|
| `sequoia_v2.db` | 主库（历史 K 线，440MB+） | `backfill.bat` 全量回填（仅基础 K 线） |
| `watchlist.txt` | 自选池 | 手工重建 |
| `industry_map.json` | 行业映射缓存 | `python scripts/refresh_industry_map.py` 重建 |
| `market_cap.json` | 市值缓存 | `python scripts/refresh_market_cap.py` 重建 |

`.env` 含密钥不入 git，需手工从旧机拷贝或重建。

---

## 许可证 | License

MIT
