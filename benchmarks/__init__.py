"""Deterministic large-workbook benchmark for Tabulint.

The benchmark generates every workbook from fixed parameters, measures the
canonical review path, and writes machine-readable results. It never commits a
generated workbook and never asserts a performance threshold.
"""
