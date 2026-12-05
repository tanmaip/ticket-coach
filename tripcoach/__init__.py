# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""tripcoach: a four-stage command-line pipeline for recorded driving trips.

    01_raw → 02_enriched → 03_events → 04_report

Each stage reads only the previous stage's folder, writes only its own, and can
be rerun on its own. See README.md ("Run it yourself") and docs/events-format.md.
"""
__version__ = "0.1.0"
ENRICHMENT_VERSION = "1.1"
EVENTS_VERSION = "1.2"
