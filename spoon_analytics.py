#!/usr/bin/env python3
"""
spoon_analytics.py - Generates a 3-month visual report from spooner.db:
1. Calendar heatmap of daily spoon expenditure (<7 = Green, 7-10 = Yellow, >11 = Red)
2. Bar chart / histogram of top "Spoon-Thieves" (highest total energy drains)
"""

import calendar
import sqlite3
from datetime import datetime, timedelta
import matplotlib.pyplot as plt
import matplotlib.patches as patches
import pandas as pd

DB_PATH = "spooner.db"
OUTPUT_FILE = "spoon_stats_3months.png"


def fetch_data(db_path: str):
    """Fetches daily totals and task breakdown for the last 90 days."""
    conn = sqlite3.connect(db_path)
    three_months_ago = int((datetime.now() - timedelta(days=90)).timestamp())

    # 1. Daily Total Expenditure Query
    daily_query = """
    SELECT 
        DATE(s.timestamp, 'unixepoch', 'localtime') AS log_date,
        SUM(CASE WHEN e.calculated_cost > 0 THEN e.calculated_cost ELSE 0 END) AS total_spent
    FROM log_sessions s
    JOIN energy_events e ON s.session_id = e.session_id
    WHERE s.timestamp >= ?
    GROUP BY log_date
    """
    df_daily = pd.read_sql_query(daily_query, conn, params=(three_months_ago,))

    # 2. Top Spoon Thieves Query
    thieves_query = """
    SELECT 
        e.task_name,
        e.category,
        ROUND(SUM(e.calculated_cost), 1) AS total_drain,
        COUNT(*) AS occurrences,
        ROUND(AVG(e.calculated_cost), 1) AS avg_cost
    FROM energy_events e
    JOIN log_sessions s ON e.session_id = s.session_id
    WHERE s.timestamp >= ? AND e.calculated_cost > 0
    GROUP BY e.task_name, e.category
    ORDER BY total_drain DESC
    LIMIT 8
    """
    df_thieves = pd.read_sql_query(thieves_query, conn, params=(three_months_ago,))
    conn.close()

    return df_daily, df_thieves


def get_color_for_spoons(spoons: float) -> str:
    """Returns color hex based on user thresholds."""
    if spoons == 0 or pd.isna(spoons):
        return "#f0f0f0"  # Light gray (no log / 0 spent)
    elif spoons < 7.0:
        return "#81c784"  # Green (< 7 spoons)
    elif 7.0 <= spoons <= 10.0:
        return "#ffd54f"  # Yellow (7 - 10 spoons)
    else:
        return "#e57373"  # Red (> 11 spoons)


def generate_report():
    df_daily, df_thieves = fetch_data(DB_PATH)
    daily_dict = dict(zip(df_daily['log_date'], df_daily['total_spent']))

    fig = plt.figure(figsize=(13, 10), dpi=150)
    fig.suptitle("12-Spoon Energy Analytics (Last 3 Months)", fontsize=16, fontweight='bold', y=0.97)

    # Calculate last 3 months
    today = datetime.now().date()
    months_to_plot = []
    for i in range(2, -1, -1):
        year = today.year
        month = today.month - i
        if month <= 0:
            month += 12
            year -= 1
        months_to_plot.append((year, month))

    grid_spec = fig.add_gridspec(2, 3, height_ratios=[1.1, 0.9], hspace=0.4, wspace=0.2)
    days_abbr = ["M", "T", "W", "T", "F", "S", "S"]

    # --- SECTION 1: CALENDAR HEATMAPS ---
    for idx, (year, month) in enumerate(months_to_plot):
        ax = fig.add_subplot(grid_spec[0, idx])
        month_name = calendar.month_name[month]

        # Clean title padding
        ax.set_title(f"{month_name} {year}", fontsize=12, fontweight='bold', pad=15)

        cal = calendar.monthcalendar(year, month)
        num_weeks = len(cal)

        # Extend top Y-bound (-1.0) so day headers sit below the title without collision
        ax.set_xlim(-0.1, 7.1)
        ax.set_ylim(-0.9, num_weeks + 0.1)
        ax.invert_yaxis()
        ax.set_aspect('equal')
        ax.axis('off')

        # Draw Day Headers (M T W T F S S) at Y = -0.4
        for d_idx, day_str in enumerate(days_abbr):
            ax.text(d_idx + 0.5, -0.4, day_str, ha='center', va='center', fontweight='bold', fontsize=9,
                    color='#666666')

        # Draw Calendar Cells
        for week_idx, week in enumerate(cal):
            for day_idx, day_num in enumerate(week):
                if day_num == 0:
                    continue

                date_str = f"{year:04d}-{month:02d}-{day_num:02d}"
                spoons_spent = daily_dict.get(date_str, 0.0)
                cell_color = get_color_for_spoons(spoons_spent)

                rect = patches.Rectangle(
                    (day_idx + 0.05, week_idx + 0.05), 0.9, 0.9,
                    linewidth=0.8, edgecolor='#cccccc', facecolor=cell_color
                )
                ax.add_patch(rect)

                # Date number (Top Left)
                ax.text(day_idx + 0.15, week_idx + 0.3, str(day_num), ha='left', va='center', fontsize=7.5,
                        color='#444444')

                # Spoons value (Center)
                if spoons_spent > 0:
                    ax.text(day_idx + 0.5, week_idx + 0.65, f"{spoons_spent:.1f}", ha='center', va='center', fontsize=8,
                            fontweight='bold', color='#111111')

    # --- CLEAN LEGEND USING PROXY PATCHES ---
    legend_elements = [
        patches.Patch(facecolor="#81c784", edgecolor="#aaaaaa", label="< 7 Spoons (Low)"),
        patches.Patch(facecolor="#ffd54f", edgecolor="#aaaaaa", label="7–10 Spoons (Mod)"),
        patches.Patch(facecolor="#e57373", edgecolor="#aaaaaa", label="> 11 Spoons (High)")
    ]
    fig.legend(
        handles=legend_elements,
        loc='center',
        bbox_to_anchor=(0.5, 0.52),
        ncol=3,
        frameon=False,
        fontsize=9.5
    )

    # --- SECTION 2: SPOON-THIEVES BAR CHART ---
    ax_bar = fig.add_subplot(grid_spec[1, :])

    if not df_thieves.empty:
        df_thieves = df_thieves.iloc[::-1]

        labels = [f"{row['task_name']}\n[{row['category'].upper()}]" for _, row in df_thieves.iterrows()]
        values = df_thieves['total_drain']

        bars = ax_bar.barh(labels, values, color='#ff8a65', edgecolor='#d84315', height=0.55)
        ax_bar.set_title("Top 'Spoon-Thieves' (Highest Cumulative Energy Drain)", fontsize=12, fontweight='bold',
                         pad=10)
        ax_bar.set_xlabel("Total Spoons Spent in Last 90 Days", fontsize=9, fontweight='bold')
        ax_bar.spines['top'].set_visible(False)
        ax_bar.spines['right'].set_visible(False)
        ax_bar.grid(axis='x', linestyle='--', alpha=0.4)

        for bar, (_, row) in zip(bars, df_thieves.iterrows()):
            width = bar.get_width()
            detail_text = f"  {width:.1f} spoons ({row['occurrences']}x logged, avg {row['avg_cost']:.1f}/task)"
            ax_bar.text(width, bar.get_y() + bar.get_height() / 2, detail_text, va='center', ha='left', fontsize=8.5,
                        color='#333333')
    else:
        ax_bar.text(0.5, 0.5, "No energy event data found for the last 90 days.", ha='center', va='center', fontsize=11)

    plt.subplots_adjust(top=0.91, bottom=0.08, left=0.12, right=0.92, hspace=0.45)
    plt.savefig(OUTPUT_FILE, dpi=300, bbox_inches='tight')
    print(f"Report successfully saved to: {OUTPUT_FILE}")


if __name__ == "__main__":
    generate_report()