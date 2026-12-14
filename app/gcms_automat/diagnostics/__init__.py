"""Standalone diagnostic tool for retention-time drift and spectral similarity.

This package only READS data and calls the existing analysis functions. The
production pipeline (gcms_automat.analysis) never imports anything from here,
so nothing in this package can change production results.
"""
