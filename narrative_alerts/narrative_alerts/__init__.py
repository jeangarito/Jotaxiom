"""Narrative Alerts: pump.fun tokens rated by the story behind them (X post, memes, people involved) plus basic
anti-rug / anti-fake-volume checks. Alerts only: it never sends a transaction."""
import os, sys

# Reuse the Jotaxiom pump.fun recorder (launch_data/launch_risk) without packaging it.
_LAUNCH_DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'launch_data')
if os.path.isdir(_LAUNCH_DATA) and _LAUNCH_DATA not in sys.path:
    sys.path.insert(0, _LAUNCH_DATA)
