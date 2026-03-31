"""Export the leaderboard from racing.db to a self-contained HTML file.

Usage:
    python utils/export_leaderboard.py
    python utils/export_leaderboard.py --db racing.db --out docs/leaderboard.html --title "Final Leaderboard"
"""

import argparse
import html
import os
import sqlite3
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(BASE_DIR, "racing.db")
DEFAULT_OUT = os.path.join(BASE_DIR, "docs", "leaderboard.html")


def fetch_data(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT * FROM leaderboard ORDER BY win_rate DESC, elo_rating DESC"
    ).fetchall()
    total_agents = conn.execute(
        "SELECT COUNT(*) FROM submissions WHERE status='active'"
    ).fetchone()[0]
    total_matches = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    completed_matches = conn.execute(
        "SELECT COUNT(*) FROM matches WHERE status='completed'"
    ).fetchone()[0]
    conn.close()
    stats = {
        "total_agents": total_agents,
        "total_matches": total_matches,
        "completed_matches": completed_matches,
    }
    return [dict(r) for r in rows], stats


REF_AGENTS = {
    '_Baseline_Agent_': {'label': 'Ref: Baseline', 'tier': 'baseline'},
    '_Easy_Agent_':     {'label': 'Ref: Easy',     'tier': 'easy'},
    '_Medium_Agent_':   {'label': 'Ref: Medium',   'tier': 'medium'},
    '_Hard_Agent_':     {'label': 'Ref: Hard',     'tier': 'hard'},
}


def render_html(rows, stats, title, exported_at):
    def e(v):
        return html.escape(str(v))

    medal = {1: "🥇", 2: "🥈", 3: "🥉"}

    table_rows = []
    for i, r in enumerate(rows, 1):
        rank = i
        rank_class = f"rank-{rank}" if rank <= 3 else ""
        rank_cell = f'<span class="{rank_class}">{medal.get(rank, rank)}</span>'

        win_rate = r.get("win_rate") or 0.0
        total_episodes = r.get("total_episodes") or 0
        total_wins = r.get("total_wins") or 0
        total_losses = r.get("total_losses") or 0
        elo = r.get("elo_rating") or 1000.0
        avg_rc = r.get("avg_route_completion") or 0.0
        name = r.get("name") or ""

        ref = REF_AGENTS.get(name)
        row_class = f"ref-agent ref-{ref['tier']}" if ref else ""
        badge = f' <span class="ref-badge ref-badge-{ref["tier"]}">{e(ref["label"])}</span>' if ref else ""

        table_rows.append(f"""
        <tr class="{row_class}">
            <td>{rank_cell}</td>
            <td>{e(name)}{badge}</td>
            <td>{win_rate:.1%}</td>
            <td>{total_episodes}</td>
            <td>{total_wins}</td>
            <td>{total_losses}</td>
            <td>{elo:.1f}</td>
            <td>{avg_rc:.1%}</td>
        </tr>""")

    rows_html = "\n".join(table_rows) if table_rows else (
        '<tr><td colspan="8" style="text-align:center;color:#64748b;padding:2rem;font-style:italic;">'
        'No submissions yet.</td></tr>'
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{e(title)}</title>
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        body {{
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
            background: #0f172a;
            color: #e2e8f0;
            min-height: 100vh;
        }}
        header {{
            background: linear-gradient(135deg, #1e293b 0%, #0f172a 100%);
            padding: 1.5rem 2rem;
            text-align: center;
            border-bottom: 1px solid #334155;
        }}
        header h1 {{ font-size: 2rem; color: #f8fafc; margin-bottom: 0.4rem; }}
        .subtitle {{ color: #94a3b8; font-size: 0.95rem; margin-bottom: 0.25rem; }}
        .exported-at {{ color: #475569; font-size: 0.8rem; }}
        .site-stats {{
            display: flex;
            justify-content: center;
            gap: 1.5rem;
            padding: 0.25rem 1rem 0;
            margin-top: 0.5rem;
            font-size: 0.85rem;
            color: #94a3b8;
        }}
        .site-stats strong {{ color: #e2e8f0; }}
        main {{
            max-width: 1000px;
            margin: 2rem auto;
            padding: 0 1rem;
        }}
        .info-note {{
            background: #1e293b;
            border: 1px solid #334155;
            border-left: 3px solid #3b82f6;
            border-radius: 4px;
            padding: 0.75rem 1rem;
            margin-bottom: 1.5rem;
            font-size: 0.85rem;
            color: #94a3b8;
        }}
        table {{
            width: 100%;
            border-collapse: collapse;
            margin-bottom: 1rem;
        }}
        th, td {{
            padding: 0.75rem 1rem;
            text-align: left;
            border-bottom: 1px solid #334155;
        }}
        th {{
            background: #1e293b;
            color: #94a3b8;
            font-weight: 600;
            font-size: 0.85rem;
            text-transform: uppercase;
            letter-spacing: 0.05em;
        }}
        td {{ font-size: 0.95rem; }}
        tr:hover {{ background: #1e293b; }}
        .rank-1 {{ color: #fbbf24; font-weight: 700; }}
        .rank-2 {{ color: #d1d5db; font-weight: 600; }}
        .rank-3 {{ color: #d97706; font-weight: 600; }}
        tr.ref-agent {{ font-style: italic; }}
        tr.ref-baseline {{ background: rgba(148, 163, 184, 0.15); }}
        tr.ref-easy     {{ background: rgba(74, 222, 128, 0.15); }}
        tr.ref-medium   {{ background: rgba(250, 204, 21, 0.15); }}
        tr.ref-hard     {{ background: rgba(248, 113, 113, 0.18); }}
        .ref-badge {{
            font-size: 0.7rem;
            font-style: normal;
            padding: 2px 7px;
            border-radius: 4px;
            margin-left: 6px;
            vertical-align: middle;
            font-weight: 700;
            letter-spacing: 0.03em;
        }}
        .ref-badge-baseline {{ background: #64748b; color: #fff; }}
        .ref-badge-easy     {{ background: #22c55e; color: #052e16; }}
        .ref-badge-medium   {{ background: #eab308; color: #422006; }}
        .ref-badge-hard     {{ background: #ef4444; color: #fff; }}
        ::-webkit-scrollbar {{ width: 8px; }}
        ::-webkit-scrollbar-track {{ background: #0f172a; }}
        ::-webkit-scrollbar-thumb {{ background: #475569; border-radius: 4px; }}
    </style>
</head>
<body>
    <header>
        <h1>MetaDrive Arena</h1>
        <p class="subtitle">{e(title)}</p>
        <p class="exported-at">Exported {e(exported_at)}</p>
        <div class="site-stats">
            <span><strong>{stats['total_agents']}</strong> Submitted Agents</span>
            <span><strong>{stats['total_matches']}</strong> Total Matches</span>
            <span><strong>{stats['completed_matches']}</strong> Completed</span>
        </div>
    </header>
    <main>
        <div class="info-note">
            Ranked by win rate (wins / episodes). ELO and avg route completion are for reference only.
        </div>
        <table>
            <thead>
                <tr>
                    <th>Rank</th>
                    <th>Name</th>
                    <th>Win Rate</th>
                    <th>Episodes</th>
                    <th>Wins</th>
                    <th>Losses</th>
                    <th>ELO</th>
                    <th>Avg Route</th>
                </tr>
            </thead>
            <tbody>
                {rows_html}
            </tbody>
        </table>
    </main>
</body>
</html>"""


def main():
    parser = argparse.ArgumentParser(description="Export leaderboard to a static HTML file.")
    parser.add_argument("--db", default=DEFAULT_DB, help=f"Path to racing.db (default: {DEFAULT_DB})")
    parser.add_argument("--out", default=DEFAULT_OUT, help=f"Output HTML path (default: {DEFAULT_OUT})")
    parser.add_argument("--title", default="CS260R Leaderboard", help="Page subtitle / tournament label")
    args = parser.parse_args()

    if not os.path.exists(args.db):
        raise SystemExit(f"DB not found: {args.db}")

    os.makedirs(os.path.dirname(args.out), exist_ok=True)

    rows, stats = fetch_data(args.db)
    exported_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    html_content = render_html(rows, stats, args.title, exported_at)

    with open(args.out, "w", encoding="utf-8") as f:
        f.write(html_content)

    print(f"Exported {len(rows)} entries → {args.out}")


if __name__ == "__main__":
    main()
