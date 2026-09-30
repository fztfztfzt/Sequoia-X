"""ZGe 回测 Web 配置页（本地零依赖，仅标准库，不引入任何第三方包）。

用法：
    python backtest_web.py [--port 8765]

启动后自动打开浏览器 http://127.0.0.1:8765
表单字段 schema 是本文件唯一数据源（FIELDS），默认值与生产定档配置
sequoia_x/backtest/presets.py::apply_final_v7 保持一致；页面点「还原定档」
即恢复该套值。回测在后台线程运行，前端轮询进度，完成后本地渲染结果。

注意：引擎内部按相对路径读 data/ 目录，本服务启动时强制 chdir 到仓库根。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from collections import deque
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import backtest_zge  # noqa: F401  引擎模块级开关（SCORE_BASE_MODE / FEE_RATE）在此模块上生效

from sequoia_x.backtest.presets import make_final_v7
from sequoia_x.core.config import get_settings
from sequoia_x.data.engine import DataEngine
from sequoia_x.notify.stock_names import get_stock_names
from sequoia_x.research import DsaClient, DsaClientError, ResearchReportStore
from sequoia_x.strategy.zge import ZGeStrategy

ROOT = Path(__file__).resolve().parent
CONFIG_DIR = ROOT / "data" / "backtest_configs"
HTML_FILE = ROOT / "backtest_web.html"
MARKET_HTML = ROOT / "market_web.html"
STATIC_DIR = ROOT / "static"
WATCHLIST_FILE = ROOT / "data" / "watchlist.txt"
INDUSTRY_FILE = ROOT / "data" / "industry_map.json"
MCAP_FILE = ROOT / "data" / "market_cap.json"
RESEARCH_STORE = ResearchReportStore(ROOT / "data" / "research_reports.json")


CONFIG_NAME_RE = re.compile(r"^[\w\-\u4e00-\u9fff]+$")


def _config_path(name: str) -> Path | None:
    clean = name.strip()
    if clean.lower().endswith(".json"):
        clean = clean[:-5]
    if not clean or not CONFIG_NAME_RE.fullmatch(clean):
        return None
    return CONFIG_DIR / f"{clean}.json"


def _dsa_client() -> DsaClient:
    settings = get_settings()
    return DsaClient(settings.dsa_base_url, settings.dsa_timeout_seconds)


# ---------------------------------------------------------------------------
# 字段 schema：与 sequoia_x/backtest/presets.py 定档配置（2026-09-07）保持同步。
# type: bool | int | float | text | select ; select 用 options 映射（值 -> 显示名）。
# ---------------------------------------------------------------------------
FIELDS: list[dict] = [
    # ---- 基本设置 ----
    {"key": "start", "label": "回测起始日", "group": "基本设置", "type": "text", "default": "2026-07-06",
     "hint": "含首日；建议与本地行情库起点对齐"},
    {"key": "end", "label": "回测结束日", "group": "基本设置", "type": "text", "default": "2026-09-04"},
    {"key": "init_cash", "label": "初始资金", "group": "基本设置", "type": "float", "default": 1000000.0},
    {"key": "exec_price", "label": "成交口径", "group": "基本设置", "type": "select", "default": "close",
     "options": {"close": "T日收盘（回测口径）", "open_next": "T+1开盘（实盘口径，含隔夜跳空）"}},
    {"key": "open_gap_max", "label": "追高保护（开盘溢价上限）", "group": "基本设置", "type": "float", "default": 0.0,
     "hint": "open_next 时开盘价高于信号收盘×(1+此值) 则放弃买入；0=关"},
    {"key": "fee_rate", "label": "手续费率", "group": "基本设置", "type": "float", "default": 0.0},
    {"key": "weak_from_date", "label": "强制切弱市日期", "group": "基本设置", "type": "text", "default": "",
     "hint": "留空=不强制；此日期起忽略强市判定，直接按弱市运行"},
    {"key": "record_label", "label": "回测台账名称", "group": "基本设置", "type": "text", "default": "Web配置回测"},
    {"key": "record_notes", "label": "回测备注", "group": "基本设置", "type": "text", "default": ""},

    # ---- 选股规则 ----
    {"key": "simple_signal", "label": "极简模式", "group": "选股规则", "type": "bool", "default": False,
     "hint": "仅 J超卖+缩量 选股，忽略择时/死叉/共振/质量分"},
    {"key": "j_consec_buy", "label": "J+连续缩量模式", "group": "选股规则", "type": "bool", "default": True},
    {"key": "j_consec_days", "label": "连续缩量天数", "group": "选股规则", "type": "int", "default": 3},
    {"key": "j_consec_loose", "label": "宽松缩量", "group": "选股规则", "type": "int", "default": 0,
     "hint": "0=严格连续递减；>0=近N日中至少 j_consec_days 日缩量（不要求连续）"},
    {"key": "j_consec_vol_ma", "label": "缩量量能上限（×20日均量）", "group": "选股规则", "type": "float", "default": 1.0,
     "hint": "0=仅量递减；>0 要求当日量 < 20日均量 × 此系数"},
    {"key": "vol_spike_ma", "label": "放量排除（×20日均量）", "group": "选股规则", "type": "float", "default": 1.2,
     "hint": "近5日量 > 20日均量×此值则不选（无论涨跌）；0=关"},
    {"key": "buy_filter", "label": "左侧买入过滤", "group": "选股规则", "type": "int", "default": 3,
     "options": {"0": "关", "1": "前3日内现新低不买", "2": "收盘<MA5且前3日新低不买", "3": "距60日高回撤<阈值不买"}},
    {"key": "buy_filter_dd", "label": "深跌回撤阈值", "group": "选股规则", "type": "float", "default": 0.25,
     "hint": "距窗口高点回撤 ≥ 此值才允许买入"},
    {"key": "buy_filter_dd_win", "label": "深跌回撤窗口（交易日）", "group": "选股规则", "type": "int", "default": 60},
    {"key": "buy_filter_dd_peak", "label": "回撤峰值法", "group": "选股规则", "type": "int", "default": 0,
     "hint": "0=窗口最高价；>0=窗口内最近的摆动高点（±N日内最高视为峰值）"},
    {"key": "buy_filter_dd_peak_j50", "label": "峰值后J须回升≥50", "group": "选股规则", "type": "bool", "default": False,
     "hint": "排除峰值后第一个 B1"},
    {"key": "skip_first_b1_after_high", "label": "前高后首个B1跳过", "group": "选股规则", "type": "bool", "default": True,
     "hint": "J 回 50+ 后再现 B1 才买"},
    {"key": "high_window", "label": "前高窗口（交易日）", "group": "选股规则", "type": "int", "default": 60},
    {"key": "sector_filter", "label": "板块强度过滤", "group": "选股规则", "type": "bool", "default": False,
     "hint": "只买强势行业（近 sector_win 日平均涨幅 ≥ 阈值）"},
    {"key": "sector_win", "label": "板块强度窗口（交易日）", "group": "选股规则", "type": "int", "default": 20},
    {"key": "sector_threshold", "label": "板块强度阈值（平均涨幅）", "group": "选股规则", "type": "float", "default": 0.0},
    {"key": "min_score", "label": "质量分门槛", "group": "选股规则", "type": "int", "default": 0},
    {"key": "deep_bonus", "label": "深超卖加分（J≤0）", "group": "选股规则", "type": "int", "default": 0},
    {"key": "require_n_shape", "label": "B1要求N型", "group": "选股规则", "type": "bool", "default": True,
     "hint": "False=仅 J超卖+缩量"},
    {"key": "resonance_window", "label": "共振检测窗口", "group": "选股规则", "type": "int", "default": 5},
    {"key": "dead_cross_veto", "label": "MACD死叉当日否决", "group": "选股规则", "type": "bool", "default": False},
    {"key": "dead_cross_deep_exempt", "label": "死叉豁免（J≤0）", "group": "选股规则", "type": "bool", "default": False},
    {"key": "score_base_mode", "label": "评分基准窗口", "group": "选股规则", "type": "select", "default": "36f",
     "options": {"36f": "36f新底（贴3M低点）", "36": "min(3M,6M)", "3": "仅3M", "6": "仅6M"}},
    {"key": "score_fresh_pct", "label": "新底阈值（%）", "group": "选股规则", "type": "float", "default": 10.0,
     "hint": "当前价距3M低点 ≤ 此百分比 视为「回落后的新底」"},

    # ---- 大盘与强市 ----
    {"key": "index_filter", "label": "大盘强势过滤", "group": "大盘与强市", "type": "int", "default": 1,
     "options": {"0": "关", "1": "沪深300近20日涨幅达标时禁止买入"}},
    {"key": "index_max_ret", "label": "强势阈值（20日涨幅）", "group": "大盘与强市", "type": "float", "default": 0.02},
    {"key": "index_ret5_filter", "label": "强转弱5日快速信号", "group": "大盘与强市", "type": "bool", "default": False,
     "hint": "20日涨幅达标但近5日≤0 视为已转弱"},
    {"key": "index_strong_buy", "label": "强势时买强势方向", "group": "大盘与强市", "type": "bool", "default": True,
     "hint": "大盘强势时不空仓，改买板块强度≥中位且近20日上涨的票"},
    {"key": "strong_j_max", "label": "强市分支J上限", "group": "大盘与强市", "type": "float", "default": 0,
     "hint": "J 超过此值（高位过热）不买；0=不设上限"},
    {"key": "strong_ret20_max", "label": "强市分支20日涨幅上限", "group": "大盘与强市", "type": "float", "default": 0,
     "hint": "防止情绪顶点追高；0=不设"},
    {"key": "clear_strong_on_weak", "label": "强转弱清仓", "group": "大盘与强市", "type": "bool", "default": False,
     "hint": "非强市日清掉强市模式买入的持仓"},
    {"key": "weak_max_total_positions", "label": "弱市持仓上限", "group": "大盘与强市", "type": "int", "default": 0,
     "hint": "0=与强市同"},
    {"key": "weak_min_buy_ratio", "label": "弱市单笔最小仓位", "group": "大盘与强市", "type": "float", "default": 0.0,
     "hint": "0=与强市同"},
    {"key": "max_daily_buy_ratio_weak", "label": "弱市每日买入上限（×净值）", "group": "大盘与强市", "type": "float", "default": 0.0,
     "hint": "0=与强市同"},

    # ---- 仓位管理 ----
    {"key": "max_positions", "label": "每日最多买入", "group": "仓位管理", "type": "int", "default": 3,
     "hint": "0=不限，按分数排序取前N"},
    {"key": "max_total_positions", "label": "总持仓上限", "group": "仓位管理", "type": "int", "default": 0,
     "hint": "0=不限；>0 买入按剩余空位裁剪"},
    {"key": "max_daily_buy_ratio", "label": "每日买入上限（×当日净值）", "group": "仓位管理", "type": "float", "default": 0.6},
    {"key": "min_buy_ratio", "label": "单笔最小仓位（×当日净值）", "group": "仓位管理", "type": "float", "default": 0.20,
     "hint": "买入金额低于此比例不买；0=关，防碎仓堆积"},
    {"key": "vol_ratio", "label": "量能卖出阈值（前日量×）", "group": "仓位管理", "type": "float", "default": 0.6667,
     "hint": "盈利中当日量 > 前日量 × 此值 且收绿柱 → 卖出"},
    {"key": "full_pos_ratio", "label": "满仓判定（市值/净值≥）", "group": "仓位管理", "type": "float", "default": 0.95},
    {"key": "reduce_half_full_days", "label": "满仓N天减半", "group": "仓位管理", "type": "int", "default": 3,
     "hint": "满仓连续 N 天后各票卖一半；0=关"},

    # ---- 卖出规则 ----
    {"key": "disable_stop_loss", "label": "关闭止损", "group": "卖出规则", "type": "bool", "default": True},
    {"key": "stop_loss_pct", "label": "止损幅度", "group": "卖出规则", "type": "float", "default": 0.05,
     "hint": "当日 low 击穿买入价×(1-此值) 触发，次日开盘卖出"},
    {"key": "stop_vol_ma", "label": "止损量能门槛（×20日均量）", "group": "卖出规则", "type": "float", "default": 1.0,
     "hint": "缩量下跌视为洗盘不止损；0=无条件止损"},
    {"key": "disable_time_stop", "label": "关闭5日不盈利", "group": "卖出规则", "type": "bool", "default": True},
    {"key": "disable_trailing", "label": "关闭移动止盈", "group": "卖出规则", "type": "bool", "default": True},
    {"key": "disable_long_shadow", "label": "关闭长上影线卖出", "group": "卖出规则", "type": "bool", "default": True},
    {"key": "partial_profit", "label": "分批止盈阈值", "group": "卖出规则", "type": "float", "default": 0.0,
     "hint": "盈利 ≥ 此值后绿柱放量/长上影只卖一部分；0=关"},
    {"key": "partial_sell_fraction", "label": "分批卖出比例", "group": "卖出规则", "type": "float", "default": 0.3333},
    {"key": "monthly_profit_clear", "label": "月末盈利清仓", "group": "卖出规则", "type": "bool", "default": True,
     "hint": "每月最后交易日盈利持仓清仓、亏损拿住"},
    {"key": "monthly_clear_day", "label": "月度清仓日", "group": "卖出规则", "type": "int", "default": 0,
     "hint": "0=每月最后交易日；>0=该自然日（含）后第一个交易日"},
]

GROUP_ORDER = ["基本设置", "选股规则", "大盘与强市", "仓位管理", "卖出规则"]
PRESET = {f["key"]: f["default"] for f in FIELDS}

# 「当前最佳策略」：与生产 sequoia_x/strategy/zge_v7.py + presets.apply_final_v7
# （2026-09-07 定档）完全一致。页面打开即默认应用；策略迭代时在此更新并同步 FIELDS default。
# 当前与 PRESET（还原定档）等价，独立常量便于日后两套分叉。
CURRENT_PRESET: dict = dict(PRESET)

# ---------------------------------------------------------------------------
# 回测任务（单任务串行，后台线程执行）
# ---------------------------------------------------------------------------
_STATE: dict = {"running": False, "stage": "", "error": None, "result": None, "kind": None}
_LOCK = threading.Lock()


def _coerce(tp: str, v):
    if tp == "bool":
        if isinstance(v, bool):
            return v
        return str(v).strip().lower() in ("1", "true", "yes", "on")
    if tp == "int":
        return int(float(v))
    if tp == "float":
        return float(v)
    if tp == "select":
        return str(v)
    return v


def collect_values(bt, exclude: set[str]) -> dict:
    """从 Backtester 实例反查字段值（提供给查看/比对用）。"""
    out = {}
    for f in FIELDS:
        key = f["key"]
        if key in exclude:
            continue
        out[key] = getattr(bt, key, f["default"])
    return out


def make_bt(values: dict):
    """以定档配置为基准构造 Backtester，再按表单覆盖（等效「还原定档+自定义差异」）。"""
    start = str(values.get("start") or PRESET["start"])
    end = str(values.get("end") or PRESET["end"])
    bt = make_final_v7(start, end)  # 构造含指标预计算，较慢；随后 apply_final_v7 已内置
    backtest_zge.SCORE_BASE_MODE = str(values.get("score_base_mode") or "36f")
    backtest_zge.SCORE_FRESH_PCT = float(values.get("score_fresh_pct") or 10.0)
    backtest_zge.FEE_RATE = float(values.get("fee_rate") or 0.0)
    for f in FIELDS:
        key = f["key"]
        if key in ("start", "end", "score_base_mode", "score_fresh_pct", "fee_rate"):
            continue
        raw = values.get(key)
        if raw is None or raw == "":
            continue  # 留空 = 保持定档默认（weak_from_date / 备注等）
        setattr(bt, key, _coerce(f["type"], raw))
    if not values.get("record_label"):
        bt.record_label = "Web配置回测"
    if values.get("record_notes"):
        bt.record_notes = str(values["record_notes"]).strip()
    return bt


def start_backtest(values: dict) -> bool:
    """启动回测任务；已有任务（回测/工具）在跑则拒绝。返回是否接受。"""
    with _TOOL_LOCK:
        if _TOOL_STATE["proc"] and _TOOL_STATE["proc"].poll() is None:
            return False
    with _LOCK:
        if _STATE["running"]:
            return False
        _STATE.update(running=True, stage="预计算指标…", error=None, result=None, kind="single")

    def _worker():
        try:
            bt = make_bt(values)
            with _LOCK:
                _STATE["stage"] = "回测中…"
            result = bt.run()
            with _LOCK:
                _STATE["result"] = result
                _STATE["stage"] = "完成"
        except Exception as exc:  # noqa: BLE001  回测异常统一上报到页面
            with _LOCK:
                _STATE["error"] = f"{type(exc).__name__}: {exc}"
                _STATE["stage"] = "失败"
        finally:
            with _LOCK:
                _STATE["running"] = False

    threading.Thread(target=_worker, daemon=True, name="backtest-job").start()
    return True


# 4 窗口对比默认窗口（与 archive/backtest_4win.py 一致；起始日可在页面修改）
DEFAULT_WINDOWS: list[tuple[str, str]] = [
    ("3-9月", "2026-03-01"),
    ("7-9月", "2026-07-06"),
    ("1年", "2025-09-01"),
    ("2年", "2024-09-01"),
]


def latest_trade_date() -> str:
    """库内最新交易日（stock_daily 表 MAX(date)），供 4 窗口对比的自动截止日。"""
    db = str(get_settings().db_path)
    with sqlite3.connect(db) as conn:
        row = conn.execute("SELECT MAX(date) FROM stock_daily").fetchone()
    return row[0] if row and row[0] else date.today().strftime("%Y-%m-%d")


def start_backtest4(values: dict, windows: list[dict], end: str = "") -> bool:
    """4 窗口对比：复用同一 Backtester（指标只预计算一次），每窗口重置状态机。"""
    with _TOOL_LOCK:
        if _TOOL_STATE["proc"] and _TOOL_STATE["proc"].poll() is None:
            return False
    with _LOCK:
        if _STATE["running"]:
            return False
        _STATE.update(running=True, stage="预计算指标…", error=None, result=None, kind="4win")

    if not windows:
        windows = [{"label": l, "start": s} for l, s in DEFAULT_WINDOWS]

    def _worker():
        try:
            end_used = end or latest_trade_date()
            first_start = min(w["start"] for w in windows)
            # 以最早起点构造一次 Backtester，之后的窗口只改 start/end 复用指标表
            bt = make_bt({**values, "start": first_start, "end": end_used})
            rows = []
            for w in windows:
                with _LOCK:
                    _STATE["stage"] = f"回测中：{w['label']}…"
                bt.start = w["start"]
                bt.end = end_used
                bt._b1_state = {}          # 重置 B1 状态机（含前高标记），避免窗口间串扰
                bt._full_days = 0
                bt._pending_orders = []
                # 沪深300 逐日数据是懒加载缓存（key 含 start/end）：窗口起点不同必须清空重载，
                # 否则早窗口缓存（如 3-9月 只覆盖 2026-01 起）会让更早窗口的强市判定全部失效
                bt._hs300 = {}
                bt._hs300_dates = []
                bt._sector_median_cache = {}
                bt.record_label = f"{w['label']}_{end_used}"
                t0 = time.time()
                result = bt.run()
                elapsed = time.time() - t0
                rows.append({
                    "label": w["label"], "start": w["start"], "end": end_used,
                    "elapsed": round(elapsed, 1),
                    "summary": result["summary"],
                    "nav_curve": result["nav_curve"],
                    "trades": result["trades"],
                    "positions": result["positions"],
                    "filtered_days": result["filtered_days"],
                    "names": result.get("names", {}),
                })
            with _LOCK:
                _STATE["result"] = {"kind": "4win", "end": end_used, "windows": rows}
                _STATE["stage"] = "完成"
        except Exception as exc:  # noqa: BLE001
            with _LOCK:
                _STATE["error"] = f"{type(exc).__name__}: {exc}"
                _STATE["stage"] = "失败"
        finally:
            with _LOCK:
                _STATE["running"] = False

    threading.Thread(target=_worker, daemon=True, name="backtest-4win-job").start()
    return True


# ---------------------------------------------------------------------------
# 工具箱：脚本功能直接集成到页面（参数化表单 + 实时输出）
# tab: daily=选股与扫描 / data=数据维护；params 定义页面可编辑参数：
#   bool→布尔开关(flag 附加)；date/text→留空跳过，有 flag 则 [flag, 值]，否则位置参数
# ---------------------------------------------------------------------------
PY_EXE = ROOT / ".venv" / "Scripts" / "python.exe"

TOOLS: list[dict] = [
    {"id": "sync", "name": "日常选股 + 推送", "tab": "daily",
     "base": ["main.py"],
     "params": [
         {"key": "full_sync", "type": "bool", "flag": "--full-sync", "default": True,
          "label": "同步全市场", "hint": "默认勾选（全市场约 55 分钟，盘中会被跳过）；取消勾选只同步自选池（约2分钟）"},
         {"key": "no_sync", "type": "bool", "flag": "--no-sync", "default": False,
          "label": "跳过同步直接选股", "hint": "用本地库现有数据跑策略并推送"},
     ],
     "desc": "同步行情（默认全市场）→ ZGe V7 选股 → KIM/飞书推送",
     "long": "日常模式（= python main.py）。先增量同步当日行情，然后运行 ZGeV7 策略选出"
             "候选票并推送。会写数据库并发推送消息，每个交易日收盘后跑一次即可。"},
    {"id": "sel", "name": "选股确认", "tab": "daily",
     "base": ["scripts/sel_today.py"],
     "params": [
         {"key": "date", "type": "date", "default": "", "label": "选股日期",
          "hint": "留空 = 库内最新交易日"},
     ],
     "desc": "按定档 V7 配置复现指定交易日选股结果",
     "long": "选股确认（= python scripts/sel_today.py [日期]）。用本地库数据按定档 V7 配置"
             "复现选股（J<20 + 三连缩量 + 深跌过滤 + 36f 评分），只读不推送。"},
    {"id": "scan", "name": "盘中预扫描", "tab": "daily",
     "base": ["scripts/intraday_scan.py"], "params": [],
     "desc": "实时行情折算重算指标，判定 14:50 前能否尾盘买入",
     "long": "盘中预扫描（= python scripts/intraday_scan.py）。拉自选池腾讯实时快照，"
             "按已交易时长折算量能重算指标，输出「预计今日触发 / 观察票」。建议 14:47 后运行，"
             "非交易时段会提示退出。"},
    {"id": "sync_to", "name": "补齐指定交易日", "bat": "—", "tab": "data",
     "base": ["scripts/sync_to_date.py"],
     "params": [
         {"key": "date", "type": "date", "default": "", "label": "终点日期（含）", "required": True,
          "hint": "必须为已完结的历史交易日；盘中漏拉昨日数据时用"},
     ],
     "desc": "全市场增量补到指定交易日（绕过盘中保护，仅限已完结日）",
     "long": "补历史日（= python scripts/sync_to_date.py 日期）。把全市场增量终点钉在指定已完结交易日，"
             "直接调引擎拉数据，不跑策略不推送。约 55 分钟，适合盘中发现昨日数据缺失时补齐。"},
    {"id": "backfill", "name": "全量回填历史 K 线", "tab": "data",
     "base": ["main.py", "--backfill"], "params": [],
     "desc": "全市场历史日线一次性灌入，约 12 分钟（新机 / 缺历史数据时用）",
     "long": "全量回填（= python main.py --backfill）。拉取全市场历史日线写入数据库，"
             "约 12 分钟。仅基础 K 线；换新 PC 或本地数据缺失时用，日常不要跑。"},
    {"id": "industry", "name": "刷新行业映射", "bat": "—", "tab": "data",
     "base": ["scripts/refresh_industry_map.py"],
     "params": [
         {"key": "watchlist_only", "type": "bool", "flag": "--watchlist-only", "default": False,
          "label": "仅自选池", "hint": "只刷新自选池股票的行业映射，速度快很多"},
     ],
     "desc": "重建 data/industry_map.json（板块强度过滤依赖）",
     "long": "刷新行业映射（= python scripts/refresh_industry_map.py [--watchlist-only]）。"
             "从腾讯接口拉股票所属行业写入 data/industry_map.json，策略板块强度过滤依赖此缓存。"},
    {"id": "marketcap", "name": "刷新市值缓存", "bat": "—", "tab": "data",
     "base": ["scripts/refresh_market_cap.py"], "params": [],
     "desc": "重建 data/market_cap.json（小市值过滤依赖）",
     "long": "刷新市值缓存（= python scripts/refresh_market_cap.py）。拉全市场总市值写入 "
             "data/market_cap.json，策略市值过滤依赖此缓存。"},
    {"id": "test", "name": "单元测试", "tab": "data",
     "base": ["-m", "pytest", "-q"],
     "params": [
         {"key": "k", "type": "text", "flag": "-k", "default": "", "label": "用例过滤表达式",
          "hint": "留空 = 跑全部；如 test_config"},
     ],
     "desc": "pytest 全量测试，约 2 分钟（改代码后验证）",
     "long": "单元测试（= python -m pytest -q [-k 表达式]）。跑 tests/ 用例"
             "（含 hypothesis 属性测试），全量约 2 分钟。"},
]

_TOOL_STATE: dict = {"proc": None, "id": None, "lines": deque(maxlen=800), "done": True, "code": None}
_TOOL_LOCK = threading.Lock()


def _tool_py() -> str:
    return str(PY_EXE) if PY_EXE.exists() else sys.executable


def build_argv(tool: dict, values: dict) -> list[str]:
    """按参数 schema 构造命令行：bool 开关附加 flag，date/text 留空跳过。"""
    argv = list(tool["base"])
    for p in tool.get("params", []):
        v = values.get(p.get("key"))
        if p["type"] == "bool":
            if v:
                argv.append(p["flag"])
            continue
        s = str(v or "").strip()
        if not s:
            continue
        if p.get("flag"):
            argv += [p["flag"], s]
        else:
            argv.append(s)
    return argv


def start_tool(tid: str, values: dict | None = None) -> bool:
    """启动工具子进程；已有工具或回测在跑则拒绝。"""
    tool = next((t for t in TOOLS if t["id"] == tid), None)
    if tool is None:
        return False
    with _LOCK:
        if _STATE["running"]:
            return False
    with _TOOL_LOCK:
        if _TOOL_STATE["proc"] and _TOOL_STATE["proc"].poll() is None:
            return False
        _TOOL_STATE.update(proc=None, id=tid, lines=deque(maxlen=800), done=False, code=None)
        _TOOL_STATE["proc"] = subprocess.Popen(  # noqa: S603  白名单 TOOLS + schema 参数
            [_tool_py(), *build_argv(tool, values or {})],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )

    def _reader():
        proc = _TOOL_STATE["proc"]
        assert proc and proc.stdout
        for line in proc.stdout:
            with _TOOL_LOCK:
                _TOOL_STATE["lines"].append(line.rstrip("\n"))
        with _TOOL_LOCK:
            _TOOL_STATE["code"] = proc.wait()
            _TOOL_STATE["done"] = True

    threading.Thread(target=_reader, daemon=True, name=f"tool-{tid}").start()
    return True


def stop_tool() -> bool:
    with _TOOL_LOCK:
        proc = _TOOL_STATE["proc"]
        if proc and proc.poll() is None:
            proc.kill()
            return True
    return False


def tool_status() -> dict:
    with _TOOL_LOCK:
        return {
            "id": _TOOL_STATE["id"],
            "running": bool(_TOOL_STATE["proc"] and _TOOL_STATE["proc"].poll() is None),
            "done": _TOOL_STATE["done"],
            "code": _TOOL_STATE["code"],
            "lines": list(_TOOL_STATE["lines"])[-400:],
        }


# ---------------------------------------------------------------------------
# 看盘页数据（只读）：market_web.html 的数据源。
# 自选池名称取 watchlist.txt；全市场代码的名称按需批量走腾讯接口补（stock_names）。
# ---------------------------------------------------------------------------
_WL_LINE = re.compile(r"^(SH|SZ)(\d{6})\s+(\S.*)$")
_INDUSTRY_PREFIX = re.compile(r"^[A-Z]\d+")
_CHUNK = 800  # SQLite 变量数上限保守值


def _load_json_map(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _short_industry(raw: str) -> str:
    """`J66货币金融服务` -> `货币金融服务`。"""
    return _INDUSTRY_PREFIX.sub("", raw or "").strip()


def _to_prefixed(symbol: str) -> str:
    return ("SH" if symbol.startswith(("6", "9")) else "SZ") + symbol


def _load_watchlist() -> list[dict]:
    """`SH600667 太极实业` -> [{symbol, code, name}]，保持文件顺序。"""
    rows: list[dict] = []
    try:
        text = WATCHLIST_FILE.read_text(encoding="utf-8")
    except OSError:
        return rows
    for line in text.splitlines():
        m = _WL_LINE.match(line.strip())
        if m:
            rows.append({
                "symbol": m.group(2),
                "code": m.group(1) + m.group(2),
                "name": m.group(3).strip(),
            })
    return rows


def _latest_bars(symbols: list[str]) -> dict[str, list[tuple]]:
    """每只票最近 2 根 K 线，用于算涨跌幅：{symbol: [(date, close, turnover), ...]} 倒序。"""
    out: dict[str, list[tuple]] = {}
    if not symbols:
        return out
    db = str(get_settings().db_path)
    with sqlite3.connect(db) as conn:
        for i in range(0, len(symbols), _CHUNK):
            part = symbols[i:i + _CHUNK]
            marks = ",".join("?" * len(part))
            sql = (
                "SELECT symbol, date, close, turnover FROM ("
                "  SELECT symbol, date, close, turnover,"
                "         ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn"
                f"  FROM stock_daily WHERE symbol IN ({marks})"
                ") WHERE rn <= 2 ORDER BY symbol, date DESC"
            )
            for sym, d, close, turnover in conn.execute(sql, part):
                out.setdefault(sym, []).append((d, close, turnover))
    return out


def market_meta() -> dict:
    return {
        "latest_date": latest_trade_date(),
        "watchlist_size": len(_load_watchlist()),
    }


def market_watchlist() -> dict:
    wl = _load_watchlist()
    bars = _latest_bars([r["symbol"] for r in wl])
    industry = _load_json_map(INDUSTRY_FILE)
    mcap = _load_json_map(MCAP_FILE)
    latest = latest_trade_date()
    rows = []
    for r in wl:
        b = bars.get(r["symbol"]) or []
        close = b[0][1] if b else None
        prev = b[1][1] if len(b) > 1 else None
        rows.append({
            **r,
            "date": b[0][0] if b else None,
            "close": close,
            "chg": (close / prev - 1) * 100 if close and prev else None,
            "turnover": b[0][2] if b else None,
            "mcap": mcap.get(r["symbol"]),
            "industry": _short_industry(industry.get(r["symbol"], "")),
            "stale": bool(b and b[0][0] != latest),
        })
    return {"date": latest, "rows": rows}


def market_search(q: str, limit: int = 40) -> dict:
    """空查询返回自选池；非空时自选池命中优先，再用库内代码补足。"""
    q = (q or "").strip()
    wl = _load_watchlist()
    if not q:
        return {"rows": [{**r, "in_watchlist": True} for r in wl[:limit]], "total": len(wl)}
    ql = q.lower()
    hits: list[dict] = []
    seen: set[str] = set()
    for r in wl:
        if ql in r["symbol"] or ql in r["name"].lower():
            hits.append({**r, "in_watchlist": True})
            seen.add(r["symbol"])
    if len(hits) < limit:
        db = str(get_settings().db_path)
        with sqlite3.connect(db) as conn:
            found = [row[0] for row in conn.execute(
                "SELECT DISTINCT symbol FROM stock_daily WHERE symbol LIKE ? ORDER BY symbol LIMIT ?",
                (f"%{q}%", limit * 2),
            )]
        extra = [s for s in found if s not in seen][: limit - len(hits)]
        if extra:
            names = get_stock_names(extra)  # 只补最终要展示的那批，避免全市场拉名称
            hits.extend({
                "symbol": s,
                "code": _to_prefixed(s),
                "name": names.get(s, s),
                "in_watchlist": False,
            } for s in extra)
    return {"rows": hits[:limit], "total": len(hits)}


_TENCENT_URL = "https://qt.gtimg.cn/q="


def _tencent_quotes(symbols: list[str]) -> dict[str, dict]:
    """腾讯实时快照 {6位代码: {...}}。返回真实价（未复权），与库内后复权价不同。"""
    out: dict[str, dict] = {}
    for i in range(0, len(symbols), 60):  # 控制 URL 长度
        part = symbols[i:i + 60]
        query = ",".join(("sh" if s.startswith(("6", "9")) else "sz") + s for s in part)
        try:
            req = urllib.request.Request(
                _TENCENT_URL + query, headers={"User-Agent": "Mozilla/5.0"}
            )
            text = urllib.request.urlopen(req, timeout=8).read().decode("gbk")
        except Exception:
            continue
        for line in text.strip().split(";"):
            f = line.split("~")
            if len(f) < 35:
                continue
            try:
                out[f[2]] = {
                    "name": f[1],
                    "price": float(f[3]),
                    "prev_close": float(f[4]),
                    "open": float(f[5]),
                    "volume": float(f[6]) * 100,  # 手 -> 股
                    "high": float(f[33]),
                    "low": float(f[34]),
                }
            except (ValueError, IndexError):
                continue
    return out


def market_quotes(symbols: list[str] | None = None) -> dict:
    """自选池实时快照；失败时返回空 rows，前端回退到库内后复权收盘。"""
    if not symbols:
        symbols = [r["symbol"] for r in _load_watchlist()]
    rows = {}
    for sym, v in _tencent_quotes(symbols).items():
        prev = v["prev_close"]
        rows[sym] = {**v, "chg": (v["price"] / prev - 1) * 100 if prev else None}
    return {"rows": rows, "count": len(rows)}


def market_kline(symbol: str, limit: int = 260) -> dict:
    sym = re.sub(r"^(SH|SZ)", "", (symbol or "").strip().upper())
    if not re.fullmatch(r"\d{6}", sym):
        return {"error": "代码格式错误，应为 6 位数字"}
    limit = max(30, min(int(limit), 1200))
    db = str(get_settings().db_path)
    with sqlite3.connect(db) as conn:
        rows = conn.execute(
            "SELECT date, open, high, low, close, volume, turnover FROM stock_daily "
            "WHERE symbol = ? ORDER BY date DESC LIMIT ?",
            (sym, limit),
        ).fetchall()
    if not rows:
        return {"error": f"库内无 {sym} 的行情数据"}
    bars = [
        {"date": d, "open": o, "high": h, "low": l, "close": c, "volume": v, "turnover": t}
        for d, o, h, l, c, v, t in reversed(rows)
    ]
    wl = next((r for r in _load_watchlist() if r["symbol"] == sym), None)
    name = wl["name"] if wl else get_stock_names([sym]).get(sym, sym)
    industry = _load_json_map(INDUSTRY_FILE)
    mcap = _load_json_map(MCAP_FILE)
    closes = [b["close"] for b in bars if b["close"] is not None]
    last, prev = bars[-1], (bars[-2] if len(bars) > 1 else None)
    return {
        "symbol": sym,
        "code": wl["code"] if wl else _to_prefixed(sym),
        "name": name,
        "in_watchlist": bool(wl),
        "industry": _short_industry(industry.get(sym, "")),
        "mcap": mcap.get(sym),
        "bars": bars,
        "stats": {
            "last_date": last["date"],
            "close": last["close"],
            "chg": (last["close"] / prev["close"] - 1) * 100
                   if prev and prev["close"] and last["close"] else None,
            "high": max(closes) if closes else None,
            "low": min(closes) if closes else None,
            "turnover_avg": sum(b["turnover"] or 0 for b in bars) / len(bars) if bars else None,
        },
    }


def research_health() -> dict:
    return _dsa_client().health()


def research_analyze(body: dict) -> dict:
    stock_code = str(body.get("stock_code") or "").strip()
    if not stock_code:
        return {"error": "缺少股票代码", "status_code": 400}
    try:
        result = _dsa_client().submit_analysis(
            stock_code,
            stock_name=str(body.get("stock_name") or "").strip() or None,
            report_type=str(body.get("report_type") or "detailed"),
            analysis_phase=str(body.get("analysis_phase") or "auto"),
        )
    except DsaClientError as exc:
        if exc.status_code == 409 and exc.payload.get("existing_task_id"):
            return {
                "task_id": exc.payload["existing_task_id"],
                "status": "processing",
                "message": "该股票已有分析任务，继续跟踪现有任务",
                "duplicate": True,
            }
        return {"error": str(exc), "status_code": exc.status_code or 503}
    return result


def research_task(task_id: str) -> dict:
    if not task_id:
        return {"error": "缺少任务 ID", "status_code": 400}
    try:
        task = _dsa_client().get_task(task_id)
        result = {"task": task}
        if task.get("status") == "completed":
            nested_result = task.get("result")
            report = nested_result.get("report") if isinstance(nested_result, dict) else None
            stock_code = nested_result.get("stock_code") if isinstance(nested_result, dict) else None
            if not isinstance(report, dict):
                report = _dsa_client().get_report(task_id)
                stock_code = (report.get("meta") or {}).get("stock_code") or stock_code
            RESEARCH_STORE.save(task_id, str(stock_code or ""), report)
            result["report"] = report
        return result
    except DsaClientError as exc:
        cached = RESEARCH_STORE.get(task_id)
        if cached:
            return {"task": {"task_id": task_id, "status": "completed", "progress": 100},
                    "report": cached["report"], "cached": True}
        return {"error": str(exc), "status_code": exc.status_code or 503}


def research_latest(stock_code: str) -> dict:
    if not stock_code:
        return {"error": "缺少股票代码", "status_code": 400}
    cached = RESEARCH_STORE.latest_for_stock(stock_code)
    return {"record": cached}


# ---------------------------------------------------------------------------
# HTTP 服务
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "SequoiaBacktestWeb/1.0"

    # ---- helpers ----
    def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _read_body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except json.JSONDecodeError:
            return {}

    def log_message(self, fmt, *args):  # 控制台安静一点
        return

    # ---- GET ----
    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path == "/":
            if HTML_FILE.exists():
                self._send(200, HTML_FILE.read_bytes(), "text/html; charset=utf-8")
            else:
                self._send(404, b"backtest_web.html not found", "text/plain")
        elif path == "/market":
            if MARKET_HTML.exists():
                self._send(200, MARKET_HTML.read_bytes(), "text/html; charset=utf-8")
            else:
                self._send(404, b"market_web.html not found", "text/plain")
        elif path == "/static/lightweight-charts.js":
            # 白名单单文件：本地内置图表库，避免依赖 CDN
            f = STATIC_DIR / "lightweight-charts.js"
            if f.exists():
                self._send(200, f.read_bytes(), "application/javascript; charset=utf-8")
            else:
                self._send(404, b"lightweight-charts.js not found", "text/plain")
        elif path == "/api/market/meta":
            self._json(market_meta())
        elif path == "/api/market/watchlist":
            self._json(market_watchlist())
        elif path == "/api/market/search":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            self._json(market_search(qs.get("q", [""])[0]))
        elif path == "/api/market/quotes":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            raw = qs.get("symbols", [""])[0]
            self._json(market_quotes([s for s in raw.split(",") if s] or None))
        elif path == "/api/market/kline":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            try:
                n = int(qs.get("limit", ["260"])[0] or 260)
            except ValueError:
                n = 260
            self._json(market_kline(qs.get("symbol", [""])[0], n))
        elif path == "/api/research/health":
            self._json(research_health())
        elif path == "/api/research/task":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            result = research_task(qs.get("task_id", [""])[0])
            self._json(result, result.pop("status_code", 200))
        elif path == "/api/research/latest":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            result = research_latest(qs.get("stock_code", [""])[0])
            self._json(result, result.pop("status_code", 200))
        elif path == "/api/schema":
            self._json({"groups": GROUP_ORDER, "fields": FIELDS})
        elif path == "/api/preset":
            self._json(PRESET)
        elif path == "/api/preset_current":
            self._json(CURRENT_PRESET)
        elif path == "/api/status":
            with _LOCK:
                self._json({
                    "running": _STATE["running"],
                    "stage": _STATE["stage"],
                    "error": _STATE["error"],
                    "kind": _STATE["kind"],
                })
        elif path == "/api/result":
            with _LOCK:
                self._json(_STATE["result"] or None)
        elif path == "/api/latest_date":
            self._json({"date": latest_trade_date()})
        elif path == "/api/tools":
            self._json([{k: t[k] for k in ("id", "name", "tab", "desc", "long", "params")}
                        for t in TOOLS])
        elif path == "/api/tools/status":
            self._json(tool_status())
        elif path == "/api/configs":
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            names = sorted(p.stem for p in CONFIG_DIR.glob("*.json"))
            self._json(names)
        elif path == "/api/config":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            cfg = _config_path(qs.get("name", [""])[0])
            if cfg is None:
                self._json({"error": "配置名不合法"}, 400)
            elif cfg.exists():
                self._json(json.loads(cfg.read_text(encoding="utf-8")))
            else:
                self._json({"error": "配置不存在"}, 404)
        else:
            self._json({"error": "not found"}, 404)

    # ---- POST ----
    def do_POST(self):  # noqa: N802
        path = self.path.split("?")[0]
        body = self._read_body()
        if path == "/api/run":
            ok = start_backtest(body.get("values") or {})
            self._json({"accepted": ok})
        elif path == "/api/run4win":
            ok = start_backtest4(
                values=body.get("values") or {},
                windows=body.get("windows") or [],
                end=str(body.get("end") or "").strip(),
            )
            self._json({"accepted": ok})
        elif path == "/api/tools/run":
            ok = start_tool(str(body.get("id") or ""), body.get("values") or {})
            self._json({"accepted": ok})
        elif path == "/api/tools/stop":
            self._json({"stopped": stop_tool()})
        elif path == "/api/research/analyze":
            result = research_analyze(body)
            self._json(result, result.pop("status_code", 202))
        elif path == "/api/config":
            name = str(body.get("name") or "").strip()
            cfg = _config_path(name)
            if cfg is None:
                self._json({"error": "配置名不合法"}, 400)
                return
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            cfg.write_text(
                json.dumps({"values": body.get("values") or {}}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            self._json({"ok": True, "name": cfg.stem})
        else:
            self._json({"error": "not found"}, 404)


def main() -> None:
    parser = argparse.ArgumentParser(description="ZGe 回测 Web 配置页")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="0.0.0.0",
                        help="监听地址；0.0.0.0 允许手机等局域网设备访问，仅本机用 127.0.0.1")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    args = parser.parse_args()

    import os
    os.chdir(ROOT)  # 引擎按相对路径读 data/，强制工作目录到仓库根

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Sequoia-X 回测配置页: http://{args.host}:{args.port}")
    print("关闭: Ctrl+C")
    if not args.no_browser:
        webbrowser.open(f"http://127.0.0.1:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
