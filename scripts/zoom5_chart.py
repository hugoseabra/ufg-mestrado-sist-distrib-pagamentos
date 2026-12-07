#!/usr/bin/env python3
"""Draw the Zoom 5 chart from the measurements of ``zoom5_curve.py`` (needs matplotlib).

Usage::

    zoom5_chart.py <zoom5.json> <chart.png>
"""

import json
import pathlib
import random
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

SURFACE, TEXT, MUTED, GRID = "#ffffff", "#191919", "#666666", "#e6e6e6"
BAND = "#c9c9c9"  # expected spread of the mean, behind the points
MEASURED = "#257de0"  # the only data series; the curves are references, drawn in gray


def expected_range(service: float, utilization: float, requests: int, runs: int = 1000):
    """Where the mean of ``requests`` response times falls in 95% of the runs of an M/M/1 queue.

    Near saturation the response times are long and strongly correlated, so the
    mean of a finite sample wanders around S / (1 - U). This simulates the same
    experiment (empty start, first 50 requests dropped) ``runs`` times and
    returns the 2.5% and 97.5% quantiles of the mean.
    """
    rng = random.Random(5)
    arrival_mean = service / utilization
    means = []
    for _ in range(runs):
        waiting, total = 0.0, 0.0
        for index in range(requests + 50):
            served = rng.expovariate(1 / service)
            if index >= 50:
                total += waiting + served
            waiting = max(0.0, waiting + served - rng.expovariate(1 / arrival_mean))
        means.append(total / requests)
    means.sort()
    return means[int(runs * 0.025)], means[int(runs * 0.975)]


def draw(data: dict, target: pathlib.Path) -> None:
    """Measured points over the two reference curves."""
    service, overhead = data["service_ms"], data["overhead_ms"]
    points = data["points"]
    grid = [u / 1000 for u in range(50, 931)]
    formula = [service / (1 - u) for u in grid]
    predicted = [value + overhead for value in formula]

    plt.rcParams["font.family"] = ["Inter", "DejaVu Sans"]
    figure, axis = plt.subplots(figsize=(9, 5.2), dpi=200, facecolor=SURFACE)
    axis.set_facecolor(SURFACE)
    axis.plot(grid, formula, color=MUTED, linewidth=1.5, linestyle=(0, (4, 3)), label="S / (1 − U)")
    axis.plot(
        grid, predicted, color=TEXT, linewidth=2,
        label=f"S / (1 − U) + caminho HTTP ({overhead:.1f} ms)".replace(".", ","),
    )  # fmt: skip
    for index, point in enumerate(points):
        low, high = expected_range(service, point["utilization"], point["requests"])
        point["expected_low_ms"], point["expected_high_ms"] = low + overhead, high + overhead
        axis.plot(
            [point["utilization"]] * 2, [low + overhead, high + overhead],
            color=BAND, linewidth=7, solid_capstyle="round", zorder=2,
            label="onde a média cai em 95% das execuções (simulação)" if index == 0 else None,
        )  # fmt: skip
        inside = low + overhead <= point["measured_ms"] <= high + overhead
        print(
            f"U = {point['utilization']:.2f}: measured {point['measured_ms']:.1f} ms,"
            f" expected {low + overhead:.1f} to {high + overhead:.1f} ms"
            f" ({'inside' if inside else 'OUTSIDE'})"
        )
    axis.scatter(
        [p["utilization"] for p in points], [p["measured_ms"] for p in points],
        s=90, color=MEASURED, edgecolors=SURFACE, linewidths=2, zorder=3,
        label="R medido pelo gateway",
    )  # fmt: skip
    for point in points:
        if point["utilization"] in (0.5, 0.9):
            axis.annotate(
                f"{point['measured_ms']:.0f} ms".replace(".", ","),
                (point["utilization"], point["measured_ms"]),
                textcoords="offset points", xytext=(-16, 10), ha="right",
                color=TEXT, fontsize=11, fontweight="medium",
            )  # fmt: skip

    axis.set_xlim(0, 1)
    axis.set_ylim(0, max(max(p["measured_ms"] for p in points), predicted[-1]) * 1.08)
    axis.set_xticks([0, 0.1, 0.3, 0.5, 0.7, 0.8, 0.9, 1.0])
    axis.set_xticklabels(["0", "0,1", "0,3", "0,5", "0,7", "0,8", "0,9", "1"])
    axis.set_xlabel("Utilização U (taxa de chegada × S)", color=MUTED, fontsize=11)
    axis.set_ylabel("Tempo de resposta médio R (ms)", color=MUTED, fontsize=11)
    axis.tick_params(colors=MUTED, length=0, labelsize=10)
    axis.grid(axis="y", color=GRID, linewidth=1)
    axis.set_axisbelow(True)
    for side in ("top", "right", "left"):
        axis.spines[side].set_visible(False)
    axis.spines["bottom"].set_color(GRID)
    axis.set_title(
        f"Zoom 5 pelo gateway: R medido contra a fórmula, S = {service:.0f} ms",
        loc="left", color=TEXT, fontsize=13, fontweight="semibold", pad=14,
    )  # fmt: skip
    legend = axis.legend(loc="upper left", frameon=False, fontsize=10.5, handlelength=2.2)
    for text in legend.get_texts():
        text.set_color(TEXT)
    figure.tight_layout()
    figure.savefig(target, facecolor=SURFACE)


if __name__ == "__main__":
    measurements = json.loads(pathlib.Path(sys.argv[1]).read_text())
    draw(measurements, pathlib.Path(sys.argv[2]))
    pathlib.Path(sys.argv[1]).write_text(json.dumps(measurements, indent=2))
    print(f"wrote {sys.argv[2]}")
