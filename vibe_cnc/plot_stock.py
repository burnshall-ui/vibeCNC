"""Matplotlib layers for the initial blank and the remaining material."""

import math

import matplotlib.patches as patches
import numpy as np
from matplotlib.collections import LineCollection

from .plot_geometry import stock_profile

# The part: a hatched section above the centre line, the turned surface below.
SECTION_FILL = '#3A4350'
SECTION_HATCH = '#4C5666'
SECTION_EDGE = '#D5DCE5'
VIEW_EDGE = '#B9C2CE'
BLANK_EDGE = '#5A626E'
STEEL = np.array([0.47, 0.52, 0.58])


def draw_blank(ax, stock, mirror, label_color):
    """The blank as it came, dashed: part of the static layer.

    What has been cut away shows where it was; the material left is drawn
    over it in the scene layer, by _sync_stock.
    """
    if not stock:
        return
    z_back = stock.z_front - stock.length
    diameter = stock.diameter
    blank = dict(linewidth=0.8, linestyle=(0, (4, 3)), edgecolor=BLANK_EDGE,
                 facecolor=(1.0, 1.0, 1.0, 0.03), zorder=0.6)
    # The upper half of the section, with the centre line as its bottom
    # edge -- the way the control draws a turned part.
    ax.add_patch(patches.Rectangle((z_back, 0.0), stock.length, diameter,
                                   gid='stock', **blank))
    if mirror:
        ax.add_patch(patches.Rectangle((z_back, -diameter), stock.length,
                                       diameter, gid='stock_view', **blank))
    # At the far end, clear of the rapids that arrive at the front face.
    ax.text(z_back, diameter, f" STOCK Ø{diameter:g}{f'/Ø{stock.bore:g}' if stock.bore else ''} × {stock.length:g}",
            ha='left', va='bottom', color=label_color, fontsize=7, clip_on=True)


def _turned_surface(model, rows=120, columns=600):
    """The lower half of the part as an RGBA image, lit like turned steel.

    Each column is a slice of the model, each row a diameter from the centre
    line down to the blank's. A slice is a cylinder seen side on: its surface
    faces the viewer at the centre line and turns away towards the edge, so
    the light it catches follows the height over its radius.

    At most `columns` slices are sampled: the edges are drawn exactly on top,
    and finer shading costs time on every playback step without showing.
    """
    every = max(1, math.ceil(len(model.outer) / columns))
    outer = np.asarray(model.outer[::every], dtype=float)
    solid = outer > np.asarray(model.inner[::every], dtype=float) + 1e-9
    reach = np.where(solid & (outer > 0.0), 2.0 * outer, 0.0)[None, :]
    height = np.linspace(0.0, -model.diameter, rows)[:, None]
    inside = (height >= -reach) & (reach > 0.0)
    t = np.clip(height / np.where(reach > 0.0, reach, 1.0), -1.0, 0.0)
    facing = np.sqrt(1.0 - t * t)

    light = np.array([-0.62, 0.78]) / np.hypot(-0.62, 0.78)
    half = light + np.array([0.0, 1.0])
    half /= np.hypot(*half)
    diffuse = np.clip(t * light[0] + facing * light[1], 0.0, 1.0)
    shine = np.clip(t * half[0] + facing * half[1], 0.0, 1.0) ** 28
    rim = np.exp(-((t + 0.93) / 0.05) ** 2)
    # Turning marks: a faint grain along Z, the same every time it is drawn.
    # 'same' uses the longer input, so cap the filter for one to three cells.
    width = min(4, outer.size)
    grain = 1.0 + 0.022 * np.convolve(np.random.default_rng(7).normal(0, 1, outer.size),
                                      np.ones(width) / width, mode='same')

    colour = STEEL * (0.10 + 0.62 * diffuse)[..., None] * grain[None, :, None]
    colour += (1.0 - diffuse)[..., None] * np.array([0.0, 0.010, 0.035])
    colour += shine[..., None] * np.array([0.90, 0.94, 1.0]) * 0.34
    colour += rim[..., None] * np.array([0.55, 0.62, 0.70]) * 0.22
    return np.dstack([np.clip(colour, 0.0, 1.0), inside.astype(float)])


def _draw_section(ax, shapes) -> list:
    """The material left, above the centre line, as a hatched section."""
    artists = []
    for xy in shapes.outlines:
        artists.append(ax.add_artist(patches.Polygon(
            xy, closed=True, facecolor=SECTION_FILL, edgecolor='none',
            zorder=0.65, gid='material')))
        # The hatching on a patch of its own: its colour is the patch's
        # edge colour, and this one has no edge to draw.
        artists.append(ax.add_artist(patches.Polygon(
            xy, closed=True, facecolor='none', edgecolor=SECTION_HATCH,
            linewidth=0, hatch='////', zorder=0.66)))
    artists.append(ax.add_collection(
        LineCollection(shapes.section, colors=SECTION_EDGE, linewidths=1.1, zorder=0.7),
        autolim=False))
    return artists


def _draw_view(ax, model, shapes) -> list:
    """The material left, below the centre line, as the turned surface.

    Lit as a cylinder seen from the front. The bore is hidden in a view,
    so it is drawn dashed, the way a drawing shows a hidden edge.
    """
    image = ax.imshow(_turned_surface(model),
                      extent=(model.z_back, model.z_front, -model.diameter, 0.0),
                      origin='upper', aspect='auto', interpolation='bilinear',
                      zorder=0.62)
    image.set_gid('view')
    artists = [image, ax.add_collection(
        LineCollection(shapes.view, colors=VIEW_EDGE, linewidths=0.9, zorder=0.7),
        autolim=False)]
    if shapes.hidden:
        artists.append(ax.add_collection(
            LineCollection(shapes.hidden, colors=VIEW_EDGE, linewidths=0.8,
                           linestyles=(0, (3, 2)), alpha=0.55, zorder=0.7),
            autolim=False))
    return artists


def draw_material(ax, model, mirror):
    """Build the material artists once for the current state of the blank."""
    shapes = stock_profile(model)
    artists = _draw_section(ax, shapes)
    if mirror:
        artists += _draw_view(ax, model, shapes)
    return artists
