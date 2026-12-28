"""Main window colours, Qt stylesheet and scaling for the operator panel."""

from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QLabel

from .fonts import mono_css, mono_families

# State word and colour for the run-state display, by simulation state.
RUN_STATES = {"STOPPED": ("STOP", "#888888"),
              "RUNNING": ("RUN", "#4AFF4A"),
              "PAUSED": ("HOLD", "#FF9900")}


def stylesheet(colors: dict) -> str:
    """Build the window stylesheet after Qt has loaded the installed fonts."""
    return f"""
    QWidget {{ background:{colors['BG_DARK']}; color:{colors['WHITE']}; font-family:{mono_css()}; }}
    QPlainTextEdit, QTextEdit {{ background:{colors['BG_BLACK']}; color:{colors['WHITE']}; border:1px solid #2A2A2A; }}
    QLineEdit {{ background:{colors['BG_BLACK']}; color:{colors['WHITE']}; border:1px solid #2A2A2A; padding:6px; }}
    QTableView {{ background:#111; gridline-color:#333; }}
    QHeaderView::section {{ background:#222; color:{colors['WHITE']}; border:0; padding:6px; }}
    QTableView::item:selected {{ background: rgba(58,255,122,0.25); color:{colors['WHITE']}; }}
    QLabel#PanelTitle {{ background:{colors['FANUC_YELLOW']}; color:#000; font-weight:600; padding:6px 10px; }}
    QPushButton#Softkey {{ background:#2A2A2A; color:{colors['WHITE']}; border:2px solid #444; border-radius:4px; padding:8px 10px; font-weight:bold; }}
    QPushButton#Softkey:hover {{ background:#333; border-color:#666; }}
    QPushButton#Softkey:pressed {{ background:#3A3A3A; }}
    QPushButton#Softkey::menu-indicator {{ image:none; width:0px; }}
    QPushButton:disabled {{ color:#666; background:#1E1E1E; border-color:#333; }}
    QLabel#RowLabel {{ color:#777; font-weight:bold; padding-right:8px; }}
    QLabel#RunState {{ background:#111; border:2px solid #333; border-radius:4px; font-weight:bold; padding:0px 8px; }}
    QStatusBar {{ background:#1A1A1A; color:{colors['CRT_GREEN']}; border-top:1px solid #333; }}
    QPushButton#PanelTab {{ background:{colors['FANUC_YELLOW']}; color:#000; font-weight:600; padding:6px 10px; border:0; }}
    QPushButton#PanelTab:checked {{ background:{colors['FANUC_YELLOW']}; }}
    QPushButton#PanelTab:!checked {{ background:#E0B300; opacity:0.75; }}

    /* Not one of the tabs: dark in the yellow row, so it is seen as a button. */
    QPushButton#PanelFold {{ background:{colors['BG_DARK']}; color:{colors['FANUC_YELLOW']}; font-weight:bold; padding:4px 14px; border:2px solid {colors['FANUC_YELLOW']}; }}
    QPushButton#PanelFold:hover {{ background:{colors['FANUC_YELLOW']}; color:#000; }}
    QPushButton#PanelFold:pressed {{ background:#CC9900; color:#000; }}

    /* The state of the program check: a display, in the colour of the worst finding. */
    QPushButton#CheckState {{ background:#111; border:2px solid #333; font-weight:bold; padding:4px 10px; text-align:left; }}
    QPushButton#CheckState:hover {{ border-color:#666; }}

    /* Control Buttons (Fanuc-Style) */
    QPushButton#CycleStart {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #00DD00, stop:1 #009900);
        color: #FFF;
        font-weight: bold;
        border: 2px solid #00FF00;
        border-radius: 4px;
        padding: 8px 10px;
    }}
    QPushButton#CycleStart:hover {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #00FF00, stop:1 #00BB00); }}
    QPushButton#CycleStart:pressed {{ background: #006600; border-color: #00AA00; }}

    QPushButton#FeedHold {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #FF9900, stop:1 #CC6600);
        color: #000;
        font-weight: bold;
        border: 2px solid #FF8800;
        border-radius: 4px;
        padding: 8px 10px;
    }}
    QPushButton#FeedHold:hover {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #FFAA00, stop:1 #DD7700); }}
    QPushButton#FeedHold:pressed {{ background: #AA5500; }}

    QPushButton#ControlReset {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #CC2222, stop:1 #881111);
        color: #FFF;
        font-weight: bold;
        border: 2px solid #FF3333;
        border-radius: 4px;
        padding: 8px 10px;
    }}
    QPushButton#ControlReset:hover {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #EE3333, stop:1 #AA1515); }}
    QPushButton#ControlReset:pressed {{ background: #660C0C; border-color: #CC2222; }}

    QPushButton#ControlToggle {{
        background: #333;
        color: #AAA;
        border: 2px solid #555;
        border-radius: 4px;
        padding: 8px 10px;
        font-weight: bold;
    }}
    QPushButton#ControlToggle:hover {{ background: #444; border-color: #666; }}
    QPushButton#ControlToggle:checked {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {colors['FANUC_YELLOW']}, stop:1 #CC9900);
        color: #000;
        border-color: {colors['FANUC_YELLOW']};
    }}
    QPushButton#ControlToggle:checked:hover {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #FFDD00, stop:1 #DDAA00);
    }}
    """


def apply_scale(window, base_pt: float, *, editor, assist, snippet, libraries, controls, dock, findings, dro):
    """Apply the same width and zoom factors to both sides of the window."""
    scale = max(0.9, min(1.6, window.width() / 1600))
    points = base_pt * scale

    def set_font(widget, factor=1.0):
        font = QFont()
        font.setFamilies(list(mono_families()))
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPointSizeF(points * factor)
        widget.setFont(font)

    set_font(editor, 0.95)
    for widget in assist:
        set_font(widget, 0.9)
    set_font(snippet, 0.85)
    for table in libraries:
        set_font(table)

    # Align both rows of keys and the run-state display.
    for control in controls:
        set_font(control, 0.95)
        control.setMinimumHeight(int(38 * scale))
    for label in window.findChildren(QLabel, "RowLabel"):
        set_font(label, 0.85)
    for title in window.findChildren(QLabel, "PanelTitle"):
        font = title.font()
        font.setPointSizeF(points * 0.95)
        font.setBold(True)
        title.setFont(font)

    for tab in (*dock.tabs, dock.toggle):
        set_font(tab)
    for tab in (*findings.tabs, findings.toggle):
        set_font(tab, 0.9)
    set_font(findings.list, 0.85)
    for panel in (dock, findings):
        if panel.is_folded():
            panel.set_folded(True)  # Refresh the height limit with the new font.
    dro.apply_scale(points)
    editor.setViewportMargins(editor.lineNumberAreaWidth(), 0, 0, 0)
