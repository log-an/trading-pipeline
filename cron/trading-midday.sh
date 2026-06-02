#!/bin/bash
# Trading — Midday (11:30am CT weekdays)
set -e
cd ~/data-pipeline
source .venv/bin/activate
PIPELINE_SESSION=midday python ingest.py --session midday
