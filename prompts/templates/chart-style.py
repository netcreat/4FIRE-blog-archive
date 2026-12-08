"""Render verified data supplied by caller; no embedded market values."""
import matplotlib.pyplot as plt
import math

def render_chart(labels, values, title, period, unit, output, suffix=""):
    if not labels or len(labels) != len(values) or not all(math.isfinite(v) for v in values):
        raise ValueError("Supply complete verified numeric data")
    fig, ax = plt.subplots(figsize=(10, max(3.2, 1.8 + .42*len(labels))), facecolor="white")
    ax.barh(labels, values, color="#2478B4")
    ax.invert_yaxis()
    ax.axvline(0, color="#777777", linewidth=.8)
    span = max(max(values),0)-min(min(values),0) or 1
    ax.set_xlim(min(min(values),0)-.20*span,max(max(values),0)+.20*span)
    for i,v in enumerate(values):
        ax.text(v+(.025*span if v>=0 else -.025*span),i,f"{v:+.2f}{suffix}",va="center",ha="left" if v>=0 else "right",color="#111111")
    ax.set_xlabel(unit)
    for label in ax.get_yticklabels():
        label.set_fontweight("bold")
    for side in ("top","right"):
        ax.spines[side].set_visible(False)
    fig.suptitle(title, x=.02, ha="left", fontweight="bold")
    ax.set_title(period,loc="left",fontsize=10)
    fig.tight_layout(rect=(0,0,1,.92))
    fig.savefig(output,dpi=180,bbox_inches="tight",facecolor="white")
    plt.close(fig)
