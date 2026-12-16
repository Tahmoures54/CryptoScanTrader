# learning/__init__.py
"""
AI Learning System for Crypto Trading Bot
Learns from mistakes and prevents repeated losses.
Also re-exports frequently misplaced GUI dialogs for backward compatibility.
"""

from .learner import TradeLearner
from .analyzer import FailureAnalyzer
from .dashboard import LearningDashboard

# ── Fix imports that should be in gui.dialogs but are referenced as learning.xxx ──
from gui.dialogs.settings_window import SettingsWindow
from gui.dialogs.premium_window import PremiumWindow
from gui.dialogs.note_window import NoteWindow
from gui.dialogs.bot_panel import TradingBotPanel, BotSettingsWindow

__all__ = [
    'TradeLearner',
    'FailureAnalyzer',
    'LearningDashboard',
    # Re-exported for compatibility
    'SettingsWindow',
    'PremiumWindow',
    'NoteWindow',
    'TradingBotPanel',
    'BotSettingsWindow',
]

__version__ = '1.0.1'

def get_version() -> str:
    """Return the current version of the learning module."""
    return __version__