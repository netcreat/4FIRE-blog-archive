"""Render the weekly IONQ three-marker price-axis comparison from verified snapshots."""
import math
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import MaxNLocator, FuncFormatter

COLORS = ("#C62828", "#2478B4", "#16803C")
LABELS = ("Put Wall", "Closing Price", "Call Wall")

def price_label(v):
    return "$" + format(v, ".2f").rstrip("0").rstrip(".")

def render_ionq_option_structure(rows, output):
    """rows: [(date_label, put_wall, closing_price, call_wall), ...],
    exactly two chronological comparable snapshots, oldest first. USD.
    Caller must verify dates, methodology, expiry scope, and prices.
    """
    if len(rows) != 2:
        raise ValueError("Supply previous and current verified weekly snapshots")
    if any(len(row) != 4 or not row[0] or
           not all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in row[1:])
           for row in rows):
        raise ValueError("Each snapshot requires date and three verified positive USD prices")
    values = [v for row in rows for v in row[1:]]
    lo, hi = min(values), max(values)
    span = max(hi - lo, hi * .06, 1)
    fig, ax = plt.subplots(figsize=(8, 5), facecolor="white")
    fig.subplots_adjust(left=.16, right=.94, top=.75, bottom=.23)
    ax.set_xlim(max(0, lo - span * .09), hi + span * .09)
    ax.set_ylim(-.65, 1.55)
    ax.xaxis.set_major_locator(MaxNLocator(nbins=5, steps=[1, 2, 2.5, 5, 10]))
    ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _: price_label(x)))
    ax.grid(axis="x", color="#D6D6D6", linestyle=(0,(2,4)), linewidth=1)
    ax.set_axisbelow(True)
    ax.tick_params(axis="x", length=0, pad=12, labelsize=11, colors="#333333")
    ax.set_yticks([])
    for spine in ax.spines.values():
        spine.set_visible(False)
    fig.suptitle("IONQ Weekly Option Structure", x=.025, y=.96,
                 ha="left", fontsize=14, color="#111111")
    for i, row in enumerate(rows):
        date, put, close, call = row
        y = 1 - i
        ax.text(-.13, y + .29, date, transform=ax.get_yaxis_transform(),
                ha="left", va="center", fontsize=12, fontweight="bold")
        ax.plot([put, call], [y, y], color="#9AC0DC", linewidth=7,
                solid_capstyle="round", zorder=2)
        # All marker x-coordinates are the actual USD values, even outside walls.
        levels = []
        for k, (v, color) in enumerate(zip((put, close, call), COLORS)):
            # Distinct nested rings preserve visibility when prices coincide.
            coincident = sum(abs(v-other)<1e-9 for other in (put,close,call)[:k])
            ax.scatter(v, y, s=max(28, 124 - 45*coincident), color=color,
                       zorder=3+k, edgecolors="white" if coincident else "none",
                       linewidths=.7)
            level = 0
            while any(l == level and abs(v-prev) < .12*span for prev,l in levels):
                level += 1
            levels.append((v, level))
            ax.annotate(price_label(v), (v,y), xytext=(0,-13-14*level),
                        textcoords="offset points", ha="center", va="top",
                        fontsize=11, color="#222222")
    handles = [Line2D([], [], linestyle="none", marker="o", markersize=6,
                      color=c, label=l) for c,l in zip(COLORS,LABELS)]
    fig.legend(handles=handles, loc="lower center", bbox_to_anchor=(.5,.025),
               ncol=3, frameon=False, fontsize=10, handletextpad=.3, columnspacing=1)
    fig.savefig(output, dpi=180, facecolor="white")
    plt.close(fig)
