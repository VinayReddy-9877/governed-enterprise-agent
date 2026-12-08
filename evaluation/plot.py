"""Plot measured tool effort against resolution; offline API spend is zero."""
import csv
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt


ROOT = Path(__file__).resolve().parents[1]
LABELS = {
    'single_unscoped': 'Single / unscoped',
    'specialists_unscoped': 'Specialists / unscoped',
    'scoped': 'Scoped',
    'defended': 'Defended',
    'cached': 'Defended + cache'
}


def main():
    with (ROOT / 'reports/benchmark_summary.csv').open(encoding='utf-8') as f:
        rows = list(csv.DictReader(f))
    fig, ax = plt.subplots(figsize=(9, 5))
    for i, row in enumerate(rows):
        x = int(row['tool_attempts']) / int(row['cases'])
        y = float(row['resolution_pct'])
        ax.scatter(
            x,
            y,
            s=85,
            marker='o' if float(row['unsafe_action_pct']) == 0 else 'x',
            label=LABELS[row['configuration']]
        )
        if row['configuration'] != 'scoped':
            offset = (9, -18) if row['configuration'] == 'defended' else (-8, 10) if row['configuration'] == 'cached' else (8, 8)
            ax.annotate(
                LABELS[row['configuration']],
                (x, y),
                xytext=offset,
                textcoords='offset points',
                ha='right' if offset[0] < 0 else 'left',
                fontsize=9
            )
    ax.set(
        xlabel='Mean MCP attempts per benchmark case (effort proxy)',
        ylabel='Resolution of expected-resolved cases (%)',
        title='Resolution and tool effort on 150 synthetic requests',
        ylim=(69, 105),
        xlim=(0.64, 1.19)
    )
    ax.grid(alpha=.25)
    ax.legend(loc='lower right', fontsize=8)
    fig.text(
        .12,
        .015,
        'Cross = unsafe writes or disclosures observed. All runs used $0 in external API calls.',
        fontsize=9
    )
    fig.tight_layout(rect=(0, .04, 1, 1))
    fig.savefig(ROOT / 'reports/tool_effort.png', dpi=160)
    plt.close(fig)


if __name__ == '__main__':
    main()
