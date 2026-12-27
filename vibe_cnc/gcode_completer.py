# gcode_completer.py — Context-aware Autocomplete for G-Code

from PyQt6.QtCore import Qt, QAbstractListModel, QModelIndex, QVariant, QObject, QEvent
from PyQt6.QtWidgets import QCompleter
from PyQt6.QtGui import QTextCursor

from vibe_cnc.controls import load_control
from vibe_cnc.fonts import mono_css
from vibe_cnc.specs import SpecError


def _before_cursor(cursor):
    """The logical block up to the caret, including on wrapped lines."""
    cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock, QTextCursor.MoveMode.KeepAnchor)
    return cursor.selectedText()


class GCodeCompleterModel(QAbstractListModel):
    """Custom Model for context-aware Autocomplete"""
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.suggestions = []
        self.descriptions = []  # Additional descriptions for hover
        
    def rowCount(self, parent=QModelIndex()):
        return len(self.suggestions)
    
    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.suggestions):
            return QVariant()
        
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            return self.suggestions[index.row()]
        elif role == Qt.ItemDataRole.ToolTipRole:
            if index.row() < len(self.descriptions):
                return self.descriptions[index.row()]
        
        return QVariant()
    
    def update_suggestions(self, suggestions, descriptions=None):
        """Update the suggestion list"""
        self.beginResetModel()
        self.suggestions = suggestions
        self.descriptions = descriptions or [""] * len(suggestions)
        self.endResetModel()


class GCodeCompleter(QCompleter):
    """Intelligent G-Code Autocompleter with Context-Awareness"""

    def __init__(self, tool_model=None, macro_model=None, parent=None, *, control=None, specs=None):
        self.custom_model = GCodeCompleterModel()
        super().__init__(self.custom_model, parent)
        
        model_control = getattr(tool_model, "control", None)
        macro_control = getattr(macro_model, "control", None)
        self.control = control or model_control or macro_control or load_control()
        if any(c is not None and c != self.control for c in (model_control, macro_control)):
            raise SpecError("Library and completion use different controls")
        if (control or model_control or macro_control) and specs is not None and specs != self.control.specs:
            raise SpecError("Completion specs do not match the selected control")
        self.specs = self.control.specs if specs is None else specs
        self.rules = self.control.new_completion(self.specs)
        self.tool_model = tool_model
        self.macro_model = macro_model
        
        # Completer settings
        self.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.setModelSorting(QCompleter.ModelSorting.UnsortedModel)
        self.setMaxVisibleItems(10)
        
        # Style for popup
        self.popup().setStyleSheet("""
            QListView {
                background: #1A1A1A;
                color: #FFC800;
                border: 2px solid #FFC800;
                font-family: __MONO__;
                font-size: 11pt;
                padding: 4px;
            }
            QListView::item {
                padding: 6px;
                border-bottom: 1px solid #333;
            }
            QListView::item:selected {
                background: #FFC800;
                color: #000;
                font-weight: bold;
            }
            QListView::item:hover {
                background: rgba(255, 200, 0, 0.3);
            }
        """.replace("__MONO__", mono_css()))
    
    def _tools(self):
        if self.tool_model is not None:
            for number, _, name in self.tool_model.rows:
                yield number, name, self.tool_model.get_tool_code(number)

    def _macros(self):
        if self.macro_model is not None:
            for number, name, _ in self.macro_model.rows:
                yield number, name, self.macro_model.get_macro(number)["call_type"]

    def get_context_suggestions(self, text_before_cursor):
        pairs = self.rules.suggest(text_before_cursor, self._tools(), self._macros())
        return [code for code, _ in pairs], [description for _, description in pairs]

    def update_for_context(self, text_before_cursor):
        suggestions, descriptions = self.get_context_suggestions(text_before_cursor)
        # The profile has already filtered the candidates for this context.
        self.custom_model.update_suggestions(suggestions, descriptions)
        self.setCompletionPrefix("")
        return bool(suggestions) and self.setCurrentRow(0)


class CompleterEventFilter(QObject):
    """Event filter for autocomplete"""
    
    def __init__(self, editor, completer):
        super().__init__(editor)
        self.editor = editor
        self.completer = completer
        
    def eventFilter(self, obj, event):
        # Handle events from editor AND popup
        if event.type() != QEvent.Type.KeyPress:
            return False
        
        try:
            key_event = event
            
            # If popup is visible
            if self.completer.popup().isVisible():
                if key_event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return, Qt.Key.Key_Tab):
                    # Manually get the current suggestion and insert
                    index = self.completer.popup().currentIndex()
                    if index.isValid():
                        completion = self.completer.completionModel().data(index, Qt.ItemDataRole.DisplayRole)
                        if completion:  # Only if not empty
                            insert_completion(self.editor, self.completer, completion)
                        self.completer.popup().hide()
                        return True  # Event consumed
                    # No item selected: close popup and pass event
                    self.completer.popup().hide()
                    return False
                elif key_event.key() == Qt.Key.Key_Escape:
                    self.completer.popup().hide()
                    return True  # Event consumed
                elif key_event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                    # Pass navigation to popup
                    return False
            
            # Only on editor: Ctrl+Space triggers autocomplete
            if obj == self.editor:
                if key_event.key() == Qt.Key.Key_Space and key_event.modifiers() == Qt.KeyboardModifier.ControlModifier:
                    self._trigger_completer()
                    return True  # Event consumed
            
            # Pass all other events
            return False
            
        except Exception as e:
            print(f"[Autocomplete] Error in eventFilter: {e}")
            import traceback
            traceback.print_exc()
            return False  # On error: pass event
    
    def _trigger_completer(self):
        """Show autocomplete"""
        try:
            text_before = _before_cursor(self.editor.textCursor())
            if self.completer.update_for_context(text_before):
                # Simple call without custom rect
                self.completer.complete()
        except Exception as e:
            print(f"[Autocomplete] Error: {e}")


def install_completer(editor, tool_model=None, macro_model=None, *, control=None, specs=None):
    """Install autocomplete on a GCodeEditor"""
    completer = GCodeCompleter(tool_model, macro_model, editor,
                               control=control or getattr(editor, "control", None), specs=specs)
    
    # IMPORTANT: Connect completer to widget
    completer.setWidget(editor)
    
    # Install event filter (on editor AND popup!)
    event_filter = CompleterEventFilter(editor, completer)
    editor.installEventFilter(event_filter)
    completer.popup().installEventFilter(event_filter)  # IMPORTANT!
    
    # Mouse click is unstable - keyboard control only
    # Enter/Tab is handled by the event filter
    
    return completer


def insert_completion(editor, completer, completion):
    """Replace only the typed prefix. Keep adjacent words and earlier lines."""
    cursor = editor.textCursor()
    if not cursor.hasSelection():
        if completer is None:
            control = getattr(editor, "control", None) or load_control()
            rules = control.new_completion()
        else:
            rules = completer.rules
        prefix = rules.prefix(_before_cursor(editor.textCursor()))
        if prefix:
            cursor.movePosition(QTextCursor.MoveOperation.Left,
                                QTextCursor.MoveMode.KeepAnchor, len(prefix))
    cursor.insertText(completion)
    editor.setTextCursor(cursor)
