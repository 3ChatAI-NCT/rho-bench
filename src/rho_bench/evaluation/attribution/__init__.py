"""Failure attribution for runs that missed the gated pass line.

Reads frozen run evidence, asks one model for the primary cause per unfinished run, and renders a report.
The taxonomy and all scene wording live in configs/attribution; this package holds no scene content.
"""
