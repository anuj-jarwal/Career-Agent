"""Plugins: folders with a `plugin.json` that add job sources and actions.

manifest.py  what a plugin may declare, and how it is checked
store.py     finding, installing, creating and turning on plugins
host.py      running one function of a plugin in its own process, and the services it may ask for
child.py     the other end of that process
"""
