#!/usr/bin/env python3
"""
PSMP Gen 7 カテゴリ別 厳密実測ヒストグラム & ECDF 可視化ツール
(`tools/evaluations/plot_vehicle_strict_histograms.py`)

車両単体〜複数〜全 1,000 台を指定して、Gen 7 厳密時系列評価（未来情報なし）を実行し、
以下の 2 枚の分析チャート（PNG）を自動生成する:

  1. `<prefix>_category_ecdf_hist.png` (結果・分布メインチャート)
     - 上段: 5 カテゴリ別（HOME_OVERNIGHT / HOME_LONG / OUT_QUICK / OUT_MEDIUM / OUT_LONG）
             滞在時間ヒストグラム（正常 vs 遅延の色分け積上げ）＋ 実測 ECDF 累積曲線
     - 下段: 厳密評価メトリクス分布
             ・複数/全車時: 車両別 長期正味DeepSleep [h/日]・長期遅延率 [%]・通常遅延率 [%] の
                            ヒストグラム ＋ 達成率 ECDF（7.0h / 1.2% 目標線、要因別色分け）
             ・単体車両時 : 正味DeepSleepヒストグラム＋ECDF、カテゴリ別遅延率、厳密評価サマリー

  2. `<prefix>_diagnostics_hist.png` (要因①〜③・省電力効率 診断チャート)
     - Panel 1: 復帰時刻 (0〜23時) 学習実績 vs 評価時遅延発生（要因①ドリフト診断）
     - Panel 2: 学習トリップ数ヒストグラム（達成 vs 未達、要因②低頻度診断 / 単体時は曜日別）
     - Panel 3: 長期駐車の発生回数＆遅延回数ヒストグラム（要因③小分母診断 / 単体時は滞在vs省電力）
     - Panel 4: カテゴリ別 正味 Deep Sleep 効率（正味DeepSleep ÷ 駐車時間 %）ヒストグラム ＋ ECDF

使用例:
  # 全 1,000 台（既定: CALIBRATED_BALANCED）
  .venv/bin/python tools/evaluations/plot_vehicle_strict_histograms.py

  # 単体車両
  .venv/bin/python tools/evaluations/plot_vehicle_strict_histograms.py -v A00001

  # 複数車両（スペース区切り・カンマ区切り両対応）
  .venv/bin/python tools/evaluations/plot_vehicle_strict_histograms.py -v B00633 A00035,B00533 --mode ALL_SLOT_OUT25

  # データグループ絞り込み・出力プレフィックス指定
  .venv/bin/python tools/evaluations/plot_vehicle_strict_histograms.py --group A -o outputs/hist_group_A
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from typing import Dict, List, Optional, Tuple

import matplotlib
matplotlib.use("Agg")
from matplotlib import font_manager
import matplotlib.gridspec as gridspec
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from psmp import LATEST_ALGO_GEN
from psmp.calibrated_policy import GEN7_MODES, GEN7_MODE_DESCRIPTIONS
from tools.evaluations.evaluate_strict_unlock_delay import load_episodes
from tools.evaluations.export_vehicle_evaluation_sheet import (
    evaluate_vehicles,
    parse_vehicle_ids,
)


CATEGORY_SPECS = [
    ("HOME_OVERNIGHT", "HOME_OVERNIGHT\n(自宅 ≦24h)", "h", 24.0),
    ("HOME_LONG", "HOME_LONG\n(自宅 >24h)", "h", 168.0),
    ("OUT_QUICK", "OUT_QUICK\n(出先 ≦25分)", "min", 25.0),
    ("OUT_MEDIUM", "OUT_MEDIUM\n(出先 25〜120分)", "min", 120.0),
    ("OUT_LONG", "OUT_LONG\n(出先 >120分)", "h", 24.0),
]


def configure_japanese_font() -> None:
    """Linux (Noto Sans CJK) または WSL (Windows 日本語フォント) を自動設定"""
    installed = {f.name for f in font_manager.fontManager.ttflist}
    for cand in ("Noto Sans CJK JP", "IPAGothic", "IPAexGothic", "TakaoPGothic"):
        if cand in installed:
            plt.rcParams["font.sans-serif"] = [cand, "DejaVu Sans", "Arial"]
            plt.rcParams["axes.unicode_minus"] = False
            return
    for win_pair in (
        ("/mnt/c/Windows/Fonts/YuGothR.ttc", "/mnt/c/Windows/Fonts/YuGothB.ttc"),
        ("/mnt/c/Windows/Fonts/meiryo.ttc", "/mnt/c/Windows/Fonts/meiryob.ttc"),
        ("/mnt/c/Windows/Fonts/msgothic.ttc", None),
    ):
        if os.path.exists(win_pair[0]):
            cache_dir = Path(tempfile.gettempdir()) / "psmp_font_cache"
            cache_dir.mkdir(parents=True, exist_ok=True)
            local_primary = cache_dir / os.path.basename(win_pair[0])
            if not local_primary.exists():
                shutil.copyfile(win_pair[0], local_primary)
            font_manager.fontManager.addfont(str(local_primary))
            if win_pair[1] and os.path.exists(win_pair[1]):
                local_bold = cache_dir / os.path.basename(win_pair[1])
                if not local_bold.exists():
                    shutil.copyfile(win_pair[1], local_bold)
                font_manager.fontManager.addfont(str(local_bold))
            prop = font_manager.FontProperties(fname=str(local_primary))
            plt.rcParams["font.sans-serif"] = [prop.get_name(), "DejaVu Sans", "Arial"]
            plt.rcParams["axes.unicode_minus"] = False
            return
    plt.rcParams["font.sans-serif"] = ["Noto Sans CJK JP", "DejaVu Sans", "Arial"]
    plt.rcParams["axes.unicode_minus"] = False


configure_japanese_font()


def assign_5_categories(ep_df: pd.DataFrame) -> pd.Series:
    """エピソードを PSMP 標準 5 カテゴリに分類する"""
    is_home = ep_df["is_home"].to_numpy(dtype=bool)
    dur_min = (ep_df["parking_h"].to_numpy(dtype=np.float64)) * 60.0
    cats = np.full(len(ep_df), "OUT_LONG", dtype=object)
    cats[is_home & (dur_min <= 1440.0)] = "HOME_OVERNIGHT"
    cats[is_home & (dur_min > 1440.0)] = "HOME_LONG"
    cats[(~is_home) & (dur_min <= 25.0)] = "OUT_QUICK"
    cats[(~is_home) & (dur_min > 25.0) & (dur_min <= 120.0)] = "OUT_MEDIUM"
    return pd.Series(cats, index=ep_df.index, name="category_5")


def _plot_ecdf_overlay(ax, values: np.ndarray, color: str = "#0f172a", label: str = "ECDF (%)") -> None:
    """ヒストグラム上に右軸 ECDF (0〜100%) ステップ曲線を描画する"""
    vals = np.asarray(values, dtype=np.float64)
    vals = vals[~np.isnan(vals)]
    if len(vals) == 0:
        return
    xs = np.sort(vals)
    ys = np.arange(1, len(xs) + 1, dtype=np.float64) / len(xs) * 100.0
    # 大量点時は間引きして描画負荷を抑える
    if len(xs) > 4000:
        idx = np.linspace(0, len(xs) - 1, 4000).astype(int)
        xs, ys = xs[idx], ys[idx]
    ax_r = ax.twinx()
    ax_r.plot(xs, ys, color=color, lw=1.9, alpha=0.9, label=label)
    ax_r.set_ylim(0, 105)
    ax_r.set_ylabel("累積割合 ECDF [%]", fontsize=8.5, color=color)
    ax_r.tick_params(axis="y", labelsize=8, colors=color)
    return ax_r


def plot_category_ecdf_histograms(
    ep_df: pd.DataFrame,
    veh_df: pd.DataFrame,
    mode: str,
    selected_vids: List[str],
    out_path: Path,
    dpi: int = 150,
) -> None:
    """
    画像 1: 5 カテゴリ別 滞在時間ヒストグラム(正常vs遅延)+ECDF & 厳密評価分布ヒストグラム+ECDF
    """
    n_veh = len(selected_vids)
    scope_str = (
        f"全 {n_veh:,} 台"
        if n_veh >= 1000
        else (f"車両 [{selected_vids[0]}]" if n_veh == 1 else f"指定 {n_veh} 台 ({', '.join(selected_vids[:5])}{'...' if n_veh > 5 else ''})")
    )

    ep = ep_df.copy()
    ep["category_5"] = assign_5_categories(ep)

    fig = plt.figure(figsize=(24, 11.2), dpi=dpi)
    gs = gridspec.GridSpec(2, 15, height_ratios=[1.05, 1.0], hspace=0.46, wspace=1.95)

    fig.suptitle(
        f"PSMP {LATEST_ALGO_GEN} カテゴリ別 厳密実測ヒストグラム & ECDF レポート — {scope_str} | Mode: {mode}\n"
        f"(厳密定義: 解錠遅延率 = Deep Sleep中IG-ON回数 ÷ 全IG-ON回数 / 省電力 = 正味Deep Sleep時間・未来情報なし)",
        fontsize=12.5,
        weight="bold",
        y=0.985,
    )

    # ------------------------------------------------------------------
    # 上段: 5 カテゴリ別 滞在時間ヒストグラム（正常 vs 遅延）＋ ECDF 曲線
    # ------------------------------------------------------------------
    for idx, (cat_key, cat_title, unit, x_cap) in enumerate(CATEGORY_SPECS):
        ax = fig.add_subplot(gs[0, idx * 3 : (idx + 1) * 3])
        sub = ep[ep["category_5"] == cat_key]
        n_sub = len(sub)
        if n_sub == 0:
            ax.text(0.5, 0.5, "該当エピソードなし", ha="center", va="center", fontsize=9.5, color="#64748b")
            ax.set_title(f"{cat_title}\n(n=0)", fontsize=9.5, weight="bold")
            continue

        vals = sub["parking_h"].to_numpy(dtype=np.float64) * (60.0 if unit == "min" else 1.0)
        delays = sub["is_delay"].to_numpy(dtype=bool)
        n_delay = int(delays.sum())
        delay_rate = n_delay / n_sub * 100.0
        p50 = float(np.percentile(vals, 50))
        p90 = float(np.percentile(vals, 90))

        # 表示上限 (上位ロングテールをクリップ表示し見やすく)
        x_max = max(x_cap, float(np.percentile(vals, 98))) if cat_key in ("HOME_LONG", "OUT_LONG") else x_cap
        x_max = min(x_max, 240.0 if cat_key == "HOME_LONG" else (48.0 if cat_key == "OUT_LONG" else x_cap))
        vals_clip = np.clip(vals, 0.0, x_max)

        bins = np.linspace(0.0, x_max, 22)
        ax.hist(
            [vals_clip[~delays], vals_clip[delays]],
            bins=bins,
            stacked=True,
            color=["#38bdf8", "#ef4444"],
            edgecolor="#ffffff",
            linewidth=0.4,
            label=["正常復帰 (Sleep)", "遅延 (DeepSleep中)"],
            alpha=0.88,
        )
        ax.axvline(min(p50, x_max), color="#1d4ed8", linestyle="--", lw=1.2, label=f"P50={p50:.1f}{unit}")
        ax.axvline(min(p90, x_max), color="#7c3aed", linestyle=":", lw=1.2, label=f"P90={p90:.1f}{unit}")

        ax_r = _plot_ecdf_overlay(ax, vals_clip, color="#0f172a", label="ECDF")
        ax.set_title(
            f"{cat_title}\nn={n_sub:,} | 遅延 {n_delay:,} ({delay_rate:.2f}%)",
            fontsize=9.2,
            weight="bold",
        )
        ax.set_xlabel(f"滞在時間 [{unit}]", fontsize=8.5)
        if idx == 0:
            ax.set_ylabel("エピソード件数", fontsize=8.5)
        ax.tick_params(labelsize=8)
        ax.grid(True, alpha=0.25)
        if idx == 0:
            ax.legend(loc="upper right", fontsize=7.0, framealpha=0.88)
        if idx != 4 and ax_r is not None:
            ax_r.set_ylabel("")

    # ------------------------------------------------------------------
    # 下段: 複数・全車時 vs 単体車両時 で最適化した 3 パネル
    # ------------------------------------------------------------------
    if n_veh >= 2:
        hl = veh_df[veh_df["長期件数"] > 0]

        # Panel B1: 長期駐車 正味 Deep Sleep [h/日] ヒストグラム + ECDF
        ax_b1 = fig.add_subplot(gs[1, 0:5])
        if len(hl) > 0:
            ls_vals = hl["長期省電力(h/日)"].dropna().to_numpy(dtype=np.float64)
            pass_7h = int((ls_vals >= 7.0).sum())
            ax_b1.hist(ls_vals, bins=24, color="#0284c7", edgecolor="white", alpha=0.85, label="対象車両数")
            ax_b1.axvline(7.0, color="#dc2626", linestyle="--", lw=2.0, label="目標 ≧7.0 h/日")
            ax_b1_r = _plot_ecdf_overlay(ax_b1, ls_vals, color="#0f172a", label="車両累積 ECDF")
            if ax_b1_r is not None:
                ax_b1_r.set_ylabel("")
            ax_b1.set_title(
                f"長期駐車 (≧72h) 正味Deep Sleep分布 & ECDF\n"
                f"7.0h達成: {pass_7h}/{len(ls_vals)}台 ({pass_7h/len(ls_vals)*100:.1f}%) | 平均 {ls_vals.mean():.2f}h / 最小 {ls_vals.min():.2f}h",
                fontsize=9.8,
                weight="bold",
            )
            ax_b1.set_xlabel("長期駐車 正味Deep Sleep [h/台日]", fontsize=9)
            ax_b1.set_ylabel("車両台数", fontsize=9)
            ax_b1.legend(loc="upper left", fontsize=8.0, framealpha=0.9)
            ax_b1.grid(True, alpha=0.25)
        else:
            ax_b1.text(0.5, 0.5, "長期駐車 (≧72h) 対象車両なし", ha="center", va="center")

        # Panel B2: 長期駐車 解錠遅延率 [%] ヒストグラム + ECDF
        ax_b2 = fig.add_subplot(gs[1, 5:10])
        if len(hl) > 0:
            ld_vals = hl["長期遅延率(%)"].dropna().to_numpy(dtype=np.float64)
            pass_ld = int((ld_vals <= 1.2).sum())
            x_cap_ld = min(40.0, max(10.0, float(np.percentile(ld_vals, 98))))
            ld_clip = np.clip(ld_vals, 0.0, x_cap_ld)
            ax_b2.hist(ld_clip, bins=24, color="#f59e0b", edgecolor="white", alpha=0.88, label="対象車両数")
            ax_b2.axvline(1.2, color="#dc2626", linestyle="--", lw=2.0, label="目標 ≦1.2%")
            ax_b2_r = _plot_ecdf_overlay(ax_b2, ld_clip, color="#0f172a", label="車両累積 ECDF")
            if ax_b2_r is not None:
                ax_b2_r.set_ylabel("")
            ax_b2.set_title(
                f"長期駐車 (≧72h) 解錠遅延率分布 & ECDF\n"
                f"1.2%以下達成: {pass_ld}/{len(ld_vals)}台 ({pass_ld/len(ld_vals)*100:.1f}%) | 平均 {ld_vals.mean():.2f}%",
                fontsize=9.8,
                weight="bold",
            )
            ax_b2.set_xlabel(f"長期駐車 解錠遅延率 [%] (上限 {x_cap_ld:.0f}% クリップ)", fontsize=9)
            ax_b2.set_ylabel("車両台数", fontsize=9)
            ax_b2.legend(loc="center right", fontsize=8.0, framealpha=0.9)
            ax_b2.grid(True, alpha=0.25)
        else:
            ax_b2.text(0.5, 0.5, "長期駐車 (≧72h) 対象車両なし", ha="center", va="center")

        # Panel B3: 通常駐車 解錠遅延率 [%] ヒストグラム（達成 / 要因①② / 未分類残差 色分け）+ ECDF
        ax_b3 = fig.add_subplot(gs[1, 10:15])
        nd_all = veh_df["通常遅延率(%)"].to_numpy(dtype=np.float64)
        pass_mask = veh_df["段階1_通常遅延判定"].to_numpy() == "PASS"
        uncls_mask = (~pass_mask) & (~veh_df["要因1_ドリフト"].to_numpy()) & (~veh_df["要因2_低頻度"].to_numpy())
        known_fail_mask = (~pass_mask) & (~uncls_mask)

        x_cap_nd = min(10.0, max(3.0, float(np.percentile(nd_all, 99))))
        bins_nd = np.linspace(0.0, x_cap_nd, 25)
        ax_b3.hist(
            [
                np.clip(nd_all[pass_mask], 0.0, x_cap_nd),
                np.clip(nd_all[known_fail_mask], 0.0, x_cap_nd),
                np.clip(nd_all[uncls_mask], 0.0, x_cap_nd),
            ],
            bins=bins_nd,
            stacked=True,
            color=["#10b981", "#f97316", "#dc2626"],
            edgecolor="white",
            linewidth=0.4,
            label=[
                f"達成 ≦1.2% ({int(pass_mask.sum())}台)",
                f"未達: 要因①②該当 ({int(known_fail_mask.sum())}台)",
                f"未達: 未分類残差 ({int(uncls_mask.sum())}台)",
            ],
            alpha=0.9,
        )
        ax_b3.axvline(1.2, color="#dc2626", linestyle="--", lw=2.0, label="目標 ≦1.2%")
        _plot_ecdf_overlay(ax_b3, np.clip(nd_all, 0.0, x_cap_nd), color="#0f172a", label="車両累積 ECDF")
        ax_b3.set_title(
            f"通常駐車 (<72h) 解錠遅延率分布 & 要因色分け ECDF\n"
            f"1.2%以下達成: {int(pass_mask.sum())}/{len(veh_df)}台 ({pass_mask.mean()*100:.1f}%) | 未分類残差: {int(uncls_mask.sum())}台",
            fontsize=9.8,
            weight="bold",
        )
        ax_b3.set_xlabel(f"通常駐車 解錠遅延率 [%] (上限 {x_cap_nd:.1f}% クリップ)", fontsize=9)
        ax_b3.set_ylabel("車両台数", fontsize=9)
        ax_b3.legend(loc="center right", fontsize=7.6, framealpha=0.92)
        ax_b3.grid(True, alpha=0.25)

    else:
        # 単体車両時: 3 パネル（正味DeepSleep分布+ECDF / カテゴリ別遅延率比較 / サマリーカード）
        vrow = veh_df.iloc[0]

        ax_b1 = fig.add_subplot(gs[1, 0:5])
        ds_home = ep.loc[ep["is_home"], "deep_sleep_h"].to_numpy(dtype=np.float64)
        ds_out = ep.loc[~ep["is_home"], "deep_sleep_h"].to_numpy(dtype=np.float64)
        ds_all = ep["deep_sleep_h"].to_numpy(dtype=np.float64)
        x_cap_ds = max(8.0, min(48.0, float(np.percentile(ds_all, 98)))) if len(ds_all) > 0 else 24.0
        bins_ds = np.linspace(0.0, x_cap_ds, 24)
        ax_b1.hist(
            [np.clip(ds_home, 0.0, x_cap_ds), np.clip(ds_out, 0.0, x_cap_ds)],
            bins=bins_ds,
            stacked=True,
            color=["#0284c7", "#14b8a6"],
            edgecolor="white",
            label=["HOME (自宅)", "OUT (外出先)"],
            alpha=0.88,
        )
        ax_b1_r = _plot_ecdf_overlay(ax_b1, np.clip(ds_all, 0.0, x_cap_ds), color="#0f172a")
        if ax_b1_r is not None:
            ax_b1_r.set_ylabel("")
        ax_b1.set_title(
            f"エピソード別 正味Deep Sleep分布 & ECDF\n1日平均: {vrow['全体省電力(h/日)']:.2f} h/日",
            fontsize=9.8,
            weight="bold",
        )
        ax_b1.set_xlabel("1駐車あたりの正味Deep Sleep [h]", fontsize=9)
        ax_b1.set_ylabel("エピソード件数", fontsize=9)
        ax_b1.legend(loc="center right", fontsize=8.0)
        ax_b1.grid(True, alpha=0.25)

        ax_b2 = fig.add_subplot(gs[1, 5:10])
        cat_labels = []
        cat_rates = []
        cat_counts = []
        for cat_key, _, _, _ in CATEGORY_SPECS:
            sub = ep[ep["category_5"] == cat_key]
            cat_labels.append(cat_key)
            cat_rates.append(float(sub["is_delay"].mean() * 100.0) if len(sub) > 0 else 0.0)
            cat_counts.append((int(sub["is_delay"].sum()), len(sub)))
        y_pos = np.arange(len(cat_labels))
        bar_cols = ["#ef4444" if r > 1.2 else "#10b981" for r in cat_rates]
        bars = ax_b2.barh(y_pos, cat_rates, color=bar_cols, edgecolor="#1e293b", alpha=0.88)
        ax_b2.axvline(1.2, color="#dc2626", linestyle="--", lw=1.8, label="目標 ≦1.2%")
        ax_b2.set_yticks(y_pos)
        ax_b2.set_yticklabels(cat_labels, fontsize=8.5)
        ax_b2.invert_yaxis()
        ax_b2.set_xlim(0, max(2.5, max(cat_rates) * 1.28))
        for bar, (nd, nt) in zip(bars, cat_counts):
            w = bar.get_width()
            ax_b2.text(w + 0.08, bar.get_y() + bar.get_height() / 2, f"{w:.2f}% ({nd}/{nt})", va="center", fontsize=8.0, weight="bold")
        ax_b2.set_title("5カテゴリ別 解錠遅延率 [%] (厳密実測)", fontsize=9.8, weight="bold")
        ax_b2.set_xlabel("解錠遅延率 [%]", fontsize=9)
        ax_b2.legend(loc="lower right", fontsize=8.0)
        ax_b2.grid(True, axis="x", alpha=0.25)

        ax_b3 = fig.add_subplot(gs[1, 10:15])
        ax_b3.axis("off")
        long_s_str = f"{vrow['長期省電力(h/日)']:.2f} h/日" if pd.notna(vrow["長期省電力(h/日)"]) else "N/A"
        long_d_str = f"{vrow['長期遅延率(%)']:.2f} %" if pd.notna(vrow["長期遅延率(%)"]) else "N/A"
        summary_txt = (
            f"【単体車両 {vrow['車両ID']} (Group {vrow['グループ']}) 厳密評価】\n"
            f"モード: {mode}\n"
            f"学習: {vrow['学習件数']:,}件 | 評価: {vrow['評価件数']:,}件 (長期 {vrow['長期件数']}件)\n\n"
            f"■ 段階1 (全条件総合: {vrow['段階1_総合判定']})\n"
            f"  ・長期駐車 省電力 : {long_s_str} [{vrow['段階1_長期7h判定']}]\n"
            f"  ・長期駐車 遅延率 : {long_d_str} [{vrow['段階1_長期遅延判定']}]\n"
            f"  ・通常駐車 遅延率 : {vrow['通常遅延率(%)']:.2f} % [{vrow['段階1_通常遅延判定']}]\n"
            f"  ・通常リピート除外: {vrow['通常遅延率_リピート除外(%)']:.2f} %\n\n"
            f"■ 段階2 (突発除外 0件: {vrow['段階2_判定']})\n"
            f"  ・非突発遅延件数  : {vrow['突発除外遅延件数(段階2)']} 件\n\n"
            f"■ 要因分類タグ\n"
            f"  ・該当要因 : {vrow['要因タグ']}\n"
            f"  ・未分類残差(要調査): {'はい' if vrow['未分類残差(要調査)'] else 'いいえ'}"
        )
        ax_b3.text(
            0.03,
            0.96,
            summary_txt,
            transform=ax_b3.transAxes,
            va="top",
            fontsize=9.2,
            color="#0f172a",
            bbox=dict(boxstyle="round,pad=0.55", facecolor="#f8fafc", edgecolor="#0284c7", lw=1.4),
        )

    fig.subplots_adjust(left=0.05, right=0.95, top=0.88, bottom=0.07)
    plt.savefig(out_path, dpi=dpi)
    plt.close(fig)


def plot_diagnostics_histograms(
    train_sub: pd.DataFrame,
    ep_df: pd.DataFrame,
    veh_df: pd.DataFrame,
    mode: str,
    selected_vids: List[str],
    out_path: Path,
    dpi: int = 150,
) -> None:
    """
    画像 2: 要因①〜③ & 正味 Deep Sleep 効率の 4 パネル診断ヒストグラム
    """
    n_veh = len(selected_vids)
    scope_str = (
        f"全 {n_veh:,} 台"
        if n_veh >= 1000
        else (f"車両 [{selected_vids[0]}]" if n_veh == 1 else f"指定 {n_veh} 台 ({', '.join(selected_vids[:5])}{'...' if n_veh > 5 else ''})")
    )

    ep = ep_df.copy()
    ep["category_5"] = assign_5_categories(ep)

    fig, axes = plt.subplots(2, 2, figsize=(17, 10.5), dpi=dpi)
    plt.subplots_adjust(hspace=0.36, wspace=0.28, top=0.90)
    fig.suptitle(
        f"PSMP {LATEST_ALGO_GEN} 要因①〜③ & 省電力効率 診断ヒストグラム — {scope_str} | Mode: {mode}",
        fontsize=13,
        weight="bold",
        y=0.975,
    )

    # ------------------------------------------------------------------
    # Panel 1 (Top-Left): 復帰時刻 (0〜23時) 学習実績 vs 評価時遅延発生（要因①）
    # ------------------------------------------------------------------
    ax1 = axes[0, 0]
    hours = np.arange(24)
    tr_hr_cnt = np.bincount(train_sub["on_hour"].to_numpy(dtype=np.int32), minlength=24)
    tr_hr_pct = tr_hr_cnt / max(1, tr_hr_cnt.sum()) * 100.0
    del_hr_cnt = np.bincount(ep.loc[ep["is_delay"], "on_hour"].to_numpy(dtype=np.int32), minlength=24)

    ax1.bar(hours - 0.18, tr_hr_pct, width=0.42, color="#93c5fd", edgecolor="#2563eb", alpha=0.8, label="学習時の乗車分布 [%]")
    ax1.set_ylabel("学習時の乗車割合 [%]", fontsize=9, color="#1d4ed8")
    ax1.set_xlabel("復帰時刻 (IG-ON 時刻 0〜23時)", fontsize=9)
    ax1.set_xticks(hours)
    ax1.tick_params(axis="x", labelsize=8)
    ax1.grid(True, alpha=0.25)

    ax1_r = ax1.twinx()
    ax1_r.bar(hours + 0.22, del_hr_cnt, width=0.42, color="#ef4444", alpha=0.88, label=f"評価時の遅延発生件数 (計 {int(del_hr_cnt.sum()):,}件)")
    ax1_r.set_ylabel("評価時の遅延発生件数 [件]", fontsize=9, color="#b91c1c")
    ax1_r.tick_params(axis="y", colors="#b91c1c", labelsize=8)

    lines1, labels1 = ax1.get_legend_handles_labels()
    lines2, labels2 = ax1_r.get_legend_handles_labels()
    ax1.legend(lines1 + lines2, labels1 + labels2, loc="upper left", fontsize=8.0, framealpha=0.9)
    ax1.set_title("1. [要因① ドリフト診断] 復帰時刻 (0〜23時): 学習実績 vs 遅延発生", fontsize=10.5, weight="bold")

    # ------------------------------------------------------------------
    # Panel 2 (Top-Right): 学習トリップ数ヒストグラム（要因②）/ 単体時は曜日別遅延
    # ------------------------------------------------------------------
    ax2 = axes[0, 1]
    if n_veh >= 2:
        tr_n = veh_df["学習件数"].to_numpy(dtype=np.float64)
        p_mask = veh_df["段階1_通常遅延判定"].to_numpy() == "PASS"
        bins_tr = np.linspace(max(0.0, tr_n.min() * 0.9), tr_n.max() * 1.02, 24)
        ax2.hist(
            [tr_n[p_mask], tr_n[~p_mask]],
            bins=bins_tr,
            stacked=True,
            color=["#10b981", "#ef4444"],
            edgecolor="white",
            label=[f"通常達成 ≦1.2% ({int(p_mask.sum())}台)", f"通常未達 >1.2% ({int((~p_mask).sum())}台)"],
            alpha=0.88,
        )
        ax2.axvline(700, color="#7c3aed", linestyle="--", lw=2.0, label="要因② 境界 (700件/年)")
        _plot_ecdf_overlay(ax2, tr_n, color="#0f172a")
        ax2.set_title("2. [要因② 低頻度診断] 年間学習トリップ数分布 (達成 vs 未達)", fontsize=10.5, weight="bold")
        ax2.set_xlabel("年間学習トリップ数 [件/年]", fontsize=9)
        ax2.set_ylabel("車両台数", fontsize=9)
        ax2.legend(loc="upper right", fontsize=8.0, framealpha=0.9)
        ax2.grid(True, alpha=0.25)
    else:
        dow_names = ["月", "火", "水", "木", "金", "土", "日"]
        d_tot = np.bincount(ep["on_dow"].to_numpy(dtype=np.int32), minlength=7)
        d_del = np.bincount(ep.loc[ep["is_delay"], "on_dow"].to_numpy(dtype=np.int32), minlength=7)
        x_d = np.arange(7)
        ax2.bar(x_d - 0.18, d_tot, width=0.38, color="#93c5fd", label="評価総件数")
        ax2_r = ax2.twinx()
        ax2_r.bar(x_d + 0.18, d_del, width=0.38, color="#ef4444", label="遅延件数")
        ax2.set_xticks(x_d)
        ax2.set_xticklabels(dow_names, fontsize=9)
        ax2.set_ylabel("総件数", fontsize=9)
        ax2_r.set_ylabel("遅延件数", fontsize=9, color="#b91c1c")
        ax2.set_title("2. 曜日別 評価総件数 vs 遅延発生件数", fontsize=10.5, weight="bold")
        ax2.grid(True, alpha=0.25)

    # ------------------------------------------------------------------
    # Panel 3 (Bottom-Left): 長期駐車の発生回数 & 遅延回数ヒストグラム（要因③）
    # ------------------------------------------------------------------
    ax3 = axes[1, 0]
    if n_veh >= 2:
        hl = veh_df[veh_df["長期件数"] > 0]
        if len(hl) > 0:
            ln = hl["長期件数"].to_numpy(dtype=np.int32)
            ld = hl["長期遅延件数"].to_numpy(dtype=np.int32)
            max_ln = int(ln.max())
            bins_ln = np.arange(0.5, max_ln + 1.5, 1.0)
            ax3.hist(
                [ln[ld == 0], ln[ld == 1], ln[ld >= 2]],
                bins=bins_ln,
                stacked=True,
                color=["#0284c7", "#f59e0b", "#dc2626"],
                edgecolor="white",
                label=[
                    f"長期遅延 0回 ({int((ld == 0).sum())}台)",
                    f"長期遅延 1回のみ [要因③] ({int((ld == 1).sum())}台)",
                    f"長期遅延 2回以上 ({int((ld >= 2).sum())}台)",
                ],
                alpha=0.9,
            )
            ax3.set_title("3. [要因③ 小分母診断] 長期駐車 発生回数(分母) × 遅延回数分布", fontsize=10.5, weight="bold")
            ax3.set_xlabel("評価期間(184日)の長期駐車 発生回数 [回] (1〜24回のため1回遅延で>4%超過)", fontsize=8.8)
            ax3.set_ylabel("車両台数", fontsize=9)
            ax3.legend(loc="upper right", fontsize=8.0, framealpha=0.92)
            ax3.grid(True, alpha=0.25)
        else:
            ax3.text(0.5, 0.5, "長期駐車対象車両なし", ha="center", va="center")
    else:
        ph = ep["parking_h"].to_numpy(dtype=np.float64)
        ds = ep["deep_sleep_h"].to_numpy(dtype=np.float64)
        dl = ep["is_delay"].to_numpy(dtype=bool)
        ax3.scatter(ph[~dl], ds[~dl], s=18, alpha=0.65, color="#0284c7", label="正常復帰")
        if dl.any():
            ax3.scatter(ph[dl], ds[dl], s=36, color="#ef4444", marker="x", lw=1.6, label=f"遅延 ({int(dl.sum())}件)")
        ax3.axvline(72.0, color="#7c3aed", linestyle="--", lw=1.5, label="長期境界 (72h)")
        ax3.set_title("3. 駐車時間 vs 正味Deep Sleep時間（遅延エピソード位置）", fontsize=10.5, weight="bold")
        ax3.set_xlabel("実駐車時間 [h]", fontsize=9)
        ax3.set_ylabel("正味Deep Sleep時間 [h]", fontsize=9)
        ax3.legend(loc="upper left", fontsize=8.0)
        ax3.grid(True, alpha=0.25)

    # ------------------------------------------------------------------
    # Panel 4 (Bottom-Right): カテゴリ別 正味 Deep Sleep 効率 (%) ヒストグラム + ECDF
    # ------------------------------------------------------------------
    ax4 = axes[1, 1]
    eff_cats = [
        ("HOME_OVERNIGHT", "HOME_OVERNIGHT (≦24h)", "#0284c7"),
        ("HOME_LONG", "HOME_LONG (>24h)", "#10b981"),
        ("OUT_MEDIUM", "OUT_MEDIUM (25〜120m)", "#f59e0b"),
        ("OUT_LONG", "OUT_LONG (>120m)", "#8b5cf6"),
    ]
    eff_all = (ep["deep_sleep_h"] / ep["parking_h"].clip(lower=1e-6) * 100.0).clip(0.0, 100.0)
    ep["sleep_eff_pct"] = eff_all

    bins_eff = np.linspace(0.0, 100.0, 21)
    for c_key, c_lbl, c_col in eff_cats:
        vals = ep.loc[ep["category_5"] == c_key, "sleep_eff_pct"].to_numpy(dtype=np.float64)
        if len(vals) == 0:
            continue
        ax4.hist(
            vals,
            bins=bins_eff,
            density=True,
            histtype="step",
            lw=2.0,
            color=c_col,
            label=f"{c_lbl}: 平均 {vals.mean():.1f}%",
        )
    _plot_ecdf_overlay(ax4, eff_all.to_numpy(dtype=np.float64), color="#0f172a", label="全エピソード ECDF")
    ax4.set_title("4. [省電力効率診断] カテゴリ別 正味Deep Sleep効率 (DeepSleep÷駐車時間) & ECDF", fontsize=10.2, weight="bold")
    ax4.set_xlabel("正味 Deep Sleep 効率 [%]", fontsize=9)
    ax4.set_ylabel("確率密度", fontsize=9)
    ax4.set_xlim(0, 100)
    ax4.legend(loc="upper center", fontsize=7.8, framealpha=0.9)
    ax4.grid(True, alpha=0.25)

    fig.subplots_adjust(left=0.05, right=0.95, top=0.88, bottom=0.07)
    plt.savefig(out_path, dpi=dpi)
    plt.close(fig)


def generate_strict_histogram_reports(
    train_ep: pd.DataFrame,
    eval_ep: pd.DataFrame,
    target_vehicles: Optional[List[str]] = None,
    group_filter: Optional[str] = None,
    mode: str = "CALIBRATED_BALANCED",
    out_prefix: Optional[str] = None,
    dpi: int = 150,
) -> Tuple[Path, Path]:
    """厳密評価を実行し、2 枚のヒストグラム＋ECDF 画像を生成する"""
    per_mode_veh, per_mode_ep, _, selected_vids = evaluate_vehicles(
        train_ep=train_ep,
        eval_ep=eval_ep,
        target_vehicles=target_vehicles,
        group_filter=group_filter,
    )

    veh_df = per_mode_veh[mode]
    ep_df = per_mode_ep[mode]
    train_sub = train_ep[train_ep["vehicle_id"].isin(set(selected_vids))]

    if out_prefix:
        prefix = out_prefix
    else:
        if len(selected_vids) == 1:
            prefix = f"outputs/strict_hist_{selected_vids[0]}"
        elif len(selected_vids) <= 5:
            prefix = f"outputs/strict_hist_{'_'.join(selected_vids)}"
        elif group_filter:
            prefix = f"outputs/strict_hist_group_{group_filter}"
        else:
            prefix = "outputs/strict_hist_all_1000"

    cat_path = Path(f"{prefix}_category_ecdf_hist.png")
    diag_path = Path(f"{prefix}_diagnostics_hist.png")
    cat_path.parent.mkdir(parents=True, exist_ok=True)

    plot_category_ecdf_histograms(ep_df, veh_df, mode, selected_vids, cat_path, dpi=dpi)
    plot_diagnostics_histograms(train_sub, ep_df, veh_df, mode, selected_vids, diag_path, dpi=dpi)
    return cat_path, diag_path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="PSMP Gen 7 カテゴリ別 厳密実測ヒストグラム & ECDF 可視化ツール（単体〜複数〜全車対応）"
    )
    parser.add_argument("--train", default="data/syn548_profile_v4_train.csv.gz")
    parser.add_argument("--eval", default="data/syn548_profile_v4_eval.csv.gz")
    parser.add_argument(
        "-v",
        "--vehicles",
        nargs="+",
        default=None,
        help="対象車両ID（単体〜複数可。スペース区切り・カンマ区切り両対応。未指定で全車）",
    )
    parser.add_argument("--vehicles-file", default=None, help="車両IDリストファイル")
    parser.add_argument("--group", choices=["A", "B"], default=None, help="データグループ絞り込み")
    parser.add_argument(
        "--mode",
        choices=list(GEN7_MODES),
        default="CALIBRATED_BALANCED",
        help="Gen 7 制御モード（既定: CALIBRATED_BALANCED）",
    )
    parser.add_argument("-o", "--out-prefix", default=None, help="出力ファイルパスのプレフィックス（拡張子不要）")
    parser.add_argument("--dpi", type=int, default=150)
    args = parser.parse_args()

    t0 = time.time()
    target_vids = parse_vehicle_ids(args.vehicles, args.vehicles_file)

    print(f"Loading train: {args.train}")
    train_ep = load_episodes(args.train)
    print(f"Loading eval : {args.eval}")
    eval_ep = load_episodes(args.eval)

    cat_path, diag_path = generate_strict_histogram_reports(
        train_ep=train_ep,
        eval_ep=eval_ep,
        target_vehicles=target_vids,
        group_filter=args.group,
        mode=args.mode,
        out_prefix=args.out_prefix,
        dpi=args.dpi,
    )

    print("\n======================================================================")
    print(f" PSMP {LATEST_ALGO_GEN} Strict Histogram & ECDF Charts Generated ({time.time() - t0:.1f}s)")
    print(f"   Mode       : {args.mode} ({GEN7_MODE_DESCRIPTIONS[args.mode]})")
    print(f"   Chart 1    : {cat_path}")
    print(f"   Chart 2    : {diag_path}")
    print("======================================================================")


if __name__ == "__main__":
    main()
