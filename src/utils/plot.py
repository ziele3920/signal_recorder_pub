"""Generate an interactive HTML plot from an fNIRS recording CSV file.

Usage:
    python -m src.utils.plot <path_to_recording.csv>
    python src/utils/plot.py <path_to_recording.csv>
"""

import logging
import re
from pathlib import Path
from collections import OrderedDict

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

logger = logging.getLogger(__name__)


# Colour palette
COLOR_760 = "#1f77b4"   # blue
COLOR_850 = "#ff7f0e"   # orange
COLOR_HBO = "#d62728"   # red
COLOR_HBR = "#2ca02c"   # green

# Regex that splits a column name into (pair, suffix)
#   "S1-D2 760"  -> ("S1-D2", "760")
#   "S1-D2 hbo"  -> ("S1-D2", "hbo")
_COL_RE = re.compile(r"^(S\d+-D\d+)\s+(760|850|hbo|hbr)$")


def _discover_pairs(columns: list[str]) -> OrderedDict:
    """Return an ordered mapping  pair_name -> {suffix: column_name}.

    Preserves the order in which pairs first appear in the CSV header.
    """
    pairs: OrderedDict[str, dict[str, str]] = OrderedDict()
    for col in columns:
        m = _COL_RE.match(col)
        if not m:
            continue
        pair, suffix = m.group(1), m.group(2)
        pairs.setdefault(pair, {})[suffix] = col
    return pairs


def generate_fnirs_recording_plots(csv_path: str | Path) -> Path:
    """Read a recording CSV and write an interactive HTML file next to it.

    Parameters
    ----------
    csv_path : str | Path
        Path to the recording CSV file.

    Returns
    -------
    Path
        Path to the generated HTML file.
    """
    csv_path = Path(csv_path)
    if not csv_path.exists():
        raise FileNotFoundError(f"Recording file not found: {csv_path}")

    df = pd.read_csv(csv_path)

    # Use relative timestamps (seconds from start) for the x-axis
    timestamps = df["timestamp"]
    x = timestamps - timestamps.iloc[0]

    pairs = _discover_pairs(df.columns.tolist())
    if not pairs:
        raise ValueError("No fNIRS channels found in the CSV header.")

    # Two subplots per pair: raw (760/850) and hbx (hbo/hbr)
    n_subplots = len(pairs) * 2
    subplot_titles: list[str] = []
    for pair in pairs:
        subplot_titles.append(f"{pair}  —  Raw")
        subplot_titles.append(f"{pair}  —  HbO / HbR")

    fig = make_subplots(
        rows=n_subplots,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.01,
        subplot_titles=subplot_titles,
    )

    for idx, (pair, suffixes) in enumerate(pairs.items()):
        raw_row = idx * 2 + 1
        hbx_row = idx * 2 + 2

        # --- Raw 760 / 850 subplot ---
        if "760" in suffixes:
            fig.add_trace(
                go.Scatter(
                    x=x, y=df[suffixes["760"]],
                    name="760 nm",
                    line=dict(color=COLOR_760, width=1),
                    legendgroup="760",
                    showlegend=(idx == 0),
                ),
                row=raw_row, col=1,
            )
        if "850" in suffixes:
            fig.add_trace(
                go.Scatter(
                    x=x, y=df[suffixes["850"]],
                    name="850 nm",
                    line=dict(color=COLOR_850, width=1),
                    legendgroup="850",
                    showlegend=(idx == 0),
                ),
                row=raw_row, col=1,
            )

        # --- HbO / HbR subplot ---
        if "hbo" in suffixes:
            fig.add_trace(
                go.Scatter(
                    x=x, y=df[suffixes["hbo"]],
                    name="HbO",
                    line=dict(color=COLOR_HBO, width=1),
                    legendgroup="hbo",
                    showlegend=(idx == 0),
                ),
                row=hbx_row, col=1,
            )
        if "hbr" in suffixes:
            fig.add_trace(
                go.Scatter(
                    x=x, y=df[suffixes["hbr"]],
                    name="HbR",
                    line=dict(color=COLOR_HBR, width=1),
                    legendgroup="hbr",
                    showlegend=(idx == 0),
                ),
                row=hbx_row, col=1,
            )

    # Label only the bottom x-axis
    fig.update_xaxes(title_text="Time (s)", row=n_subplots, col=1)

    fig.update_layout(
        title=f"fNIRS Recording  —  {csv_path.name}",
        height=280 * n_subplots,
        legend=dict(orientation="h", yanchor="bottom", y=1.0, xanchor="center", x=0.5),
        template="plotly_white",
        hovermode="x unified",
    )

    out_path = csv_path.with_suffix(".html")
    fig.write_html(str(out_path))
    logger.info(f"Plot saved to {out_path}")
    return out_path


if __name__ == "__main__":

    file_path = r'D:\Projects\IB\signal_recorder\recordings\recording_20260222_181752_SpectrumC23Sim.csv'
    # file_path = r'D:\Projects\IB\signal_recorder\assets\plugins\devices\spectrum_c23\sim_data.csv'


    generate_fnirs_recording_plots(file_path)
